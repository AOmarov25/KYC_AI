"""``/research`` Telegram surface — Phase 14.

Wires the orchestrator's nine-phase workflow into aiogram's FSM:

  user runs ``/research <вопрос>``
  → state ``clarifying``: bot asks N≤10 clarifying questions, user
    answers; can interrupt with ``хватит`` / ``stop`` / ``/cancel``
  → state ``awaiting_plan_approval``: bot renders plan with inline
    [✅ Подтвердить] [✏ Изменить] [✖ Отменить] keyboard
  → ``awaiting_plan_edit`` if user clicked Edit: replies with new
    plan as plain text, lines become steps
  → ``executing``: live-updated progress bubble while the
    orchestrator iterates the plan; an inline [⛔ Остановить]
    cancels mid-flight
  → ``awaiting_format``: inline [docx] [md] [txt] keyboard
  → ``delivering``: report built via ``build_file`` and shipped as
    a Telegram document; temp scratch (vault tag /
    cloud /temp/research/<sid>/) cleaned up

Session state is mirrored to Redis (24 h TTL) for resumption across
bot restarts and to the ``research_sessions`` Postgres row for
admin-side audit.
"""

from __future__ import annotations

import asyncio
import html
import json
import re
import uuid
from contextlib import suppress
from datetime import UTC, datetime
from typing import Any

import structlog
from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from kycai.config.plans import has_research
from kycai.config.settings import get_settings
from kycai.db.queries import get_user_plan
from kycai.profile.service import get_or_create_user
from kycai.research import models as M
from kycai.research import orchestrator as O
from kycai.research.quotas import (
    ResearchQuotaExceeded,
    consume,
    peek_quota,
)
from kycai.tools.file_builders import FileBuildError, build_file

log = structlog.get_logger(__name__)


# ── FSM states ────────────────────────────────────────────────────────────


class ResearchFSM(StatesGroup):
    clarifying = State()
    awaiting_plan_approval = State()
    awaiting_plan_edit = State()
    awaiting_sources_approval = State()  # Phase F.7
    executing = State()
    awaiting_format = State()


# ── Redis I/O ─────────────────────────────────────────────────────────────


async def _save_session(redis: Any, session: M.ResearchSessionState) -> None:
    if redis is None:
        return
    try:
        await redis.set(
            M.session_key(session.tid),
            json.dumps(session.to_dict(), ensure_ascii=False),
            ex=M.SESSION_TTL_SECONDS,
        )
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "research.session_save_failed",
            tid=session.tid, error=str(exc),
        )


async def _load_session(
    redis: Any, tid: int,
) -> M.ResearchSessionState | None:
    if redis is None:
        return None
    try:
        raw = await redis.get(M.session_key(tid))
    except Exception:
        return None
    if not raw:
        return None
    if isinstance(raw, bytes):
        raw = raw.decode()
    try:
        return M.ResearchSessionState.from_dict(json.loads(raw))
    except Exception as exc:  # noqa: BLE001
        log.warning("research.session_load_failed", tid=tid, error=str(exc))
        return None


async def _delete_session(redis: Any, tid: int) -> None:
    if redis is None:
        return
    with suppress(Exception):
        await redis.delete(M.session_key(tid))


# Materials are stored in a sibling Redis key so they survive a bot
# restart and a /research-resume can pick up where execute_plan left
# off (per spec §10 "Возможность повторного запуска с сохранёнными
# данными" + v2 known-limitation closure).


def _sources_key(tid: int) -> str:
    """Redis key for the pre-fetch source candidates awaiting user
    approval (Phase F.7)."""
    return f"research:sources:{tid}"


async def _save_sources(
    redis: Any, tid: int, sources: list[O.SourceCandidate],
) -> None:
    payload = [
        {
            "step_idx": s.step_idx,
            "step_title": s.step_title,
            "url": s.url,
            "title": s.title,
            "snippet": s.snippet,
        }
        for s in sources
    ]
    await redis.set(_sources_key(tid), json.dumps(payload), ex=86400)


async def _load_sources(
    redis: Any, tid: int,
) -> list[O.SourceCandidate] | None:
    raw = await redis.get(_sources_key(tid))
    if raw is None:
        return None
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    try:
        items = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return [
        O.SourceCandidate(
            step_idx=int(it["step_idx"]),
            step_title=it.get("step_title", ""),
            url=it["url"],
            title=it.get("title", ""),
            snippet=it.get("snippet", ""),
        )
        for it in items
    ]


async def _delete_sources(redis: Any, tid: int) -> None:
    await redis.delete(_sources_key(tid))


def _materials_key(tid: int) -> str:
    return f"kycai:research:materials:tg:{tid}"


async def _save_materials(
    redis: Any, tid: int, materials: list[dict[str, Any]],
) -> None:
    if redis is None:
        return
    try:
        await redis.set(
            _materials_key(tid),
            json.dumps(materials, ensure_ascii=False),
            ex=M.SESSION_TTL_SECONDS,
        )
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "research.materials_save_failed", tid=tid, error=str(exc),
        )


async def _load_materials(
    redis: Any, tid: int,
) -> list[dict[str, Any]] | None:
    if redis is None:
        return None
    try:
        raw = await redis.get(_materials_key(tid))
    except Exception:
        return None
    if not raw:
        return None
    if isinstance(raw, bytes):
        raw = raw.decode()
    try:
        return json.loads(raw)
    except Exception:
        return None


async def _delete_materials(redis: Any, tid: int) -> None:
    if redis is None:
        return
    with suppress(Exception):
        await redis.delete(_materials_key(tid))


async def _cleanup_temp(
    *,
    session_factory: Any,
    tid: int,
    plan: str,
    session_id: str,
) -> None:
    """Best-effort temp-scratch wipe (vault + cloud) at session end."""
    try:
        from kycai.research.temp import cleanup_session

        counts = await cleanup_session(
            session_factory=session_factory,
            tid=tid,
            plan=plan,
            session_id=session_id,
        )
        if counts.get("vault") or counts.get("cloud"):
            log.info(
                "research.cleanup.summary",
                tid=tid, sid=session_id,
                vault=counts["vault"], cloud=counts["cloud"],
            )
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "research.cleanup_failed",
            tid=tid, sid=session_id, error=str(exc),
        )


# ── Persistence (Postgres) ────────────────────────────────────────────────


async def _persist_create(
    *, session_factory: Any, tid: int, session: M.ResearchSessionState,
) -> None:
    """Insert the initial ``research_sessions`` row."""
    from kycai.db.models import ResearchSession

    try:
        async with session_factory() as db:
            user = await get_or_create_user(db, tid)
            row = ResearchSession(
                id=uuid.UUID(session.session_id),
                user_id=user.id,
                tid=tid,
                question=session.question,
                state=session.state,
            )
            db.add(row)
            await db.commit()
    except Exception as exc:  # noqa: BLE001
        log.warning("research.persist_create_failed", tid=tid, error=str(exc))


async def _persist_finalize(
    *,
    session_factory: Any,
    session: M.ResearchSessionState,
    success: bool,
    error: str | None = None,
) -> None:
    from sqlalchemy import update

    from kycai.db.models import ResearchSession

    try:
        async with session_factory() as db:
            await db.execute(
                update(ResearchSession)
                .where(ResearchSession.id == uuid.UUID(session.session_id))
                .values(
                    state=session.state,
                    finished_at=datetime.now(UTC),
                    delivery_format=session.delivery_format,
                    clarify_iterations=session.clarify_iterations,
                    sources_found=sum(s.sources_found for s in session.plan),
                    sources_fetched=sum(s.sources_fetched for s in session.plan),
                    plan=[
                        {
                            "title": s.title,
                            "description": s.description,
                            "status": s.status,
                            "sources_found": s.sources_found,
                            "sources_fetched": s.sources_fetched,
                            "output_summary": s.output_summary,
                        }
                        for s in session.plan
                    ],
                    success=success,
                    error=error,
                )
            )
            await db.commit()
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "research.persist_finalize_failed",
            sid=session.session_id,
            error=str(exc),
        )


# ── UI helpers ────────────────────────────────────────────────────────────


def _plan_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Подтвердить", callback_data="rsh:approve"),
                InlineKeyboardButton(text="✏ Изменить", callback_data="rsh:edit"),
                InlineKeyboardButton(text="✖ Отменить", callback_data="rsh:cancel"),
            ]
        ]
    )


def _format_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📕 pdf", callback_data="rsh:fmt:pdf"),
                InlineKeyboardButton(text="📄 docx", callback_data="rsh:fmt:docx"),
            ],
            [
                InlineKeyboardButton(text="📝 md", callback_data="rsh:fmt:md"),
                InlineKeyboardButton(text="📋 txt", callback_data="rsh:fmt:txt"),
            ],
        ]
    )


def _stop_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="⛔ Остановить", callback_data="rsh:stop")]
        ]
    )


def _sources_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Подтвердить", callback_data="rsh:src:approve"),
                InlineKeyboardButton(text="✖ Отменить", callback_data="rsh:cancel"),
            ]
        ]
    )


# Telegram messages cap at 4096 chars but at ~4096 BYTES for entity
# parsing. Cyrillic = 2 bytes/char in UTF-8, so a ~2050-char Russian
# message can already exceed the byte budget. We measure in bytes and
# ALWAYS break at a full line boundary so a partial ``<a href="…"``
# never reaches Telegram. Phase A (research-deep-overhaul).
_BUBBLE_BYTE_BUDGET = 3500


def _render_sources(candidates: list[O.SourceCandidate]) -> str:
    """Render the pre-fetch source list grouped by plan step.

    Every dynamic substitution is HTML-escaped (URL, title, host,
    step title) — Telegram's parser previously crashed on bare ``&``
    in URLs and on titles containing ``<``/``>``. The byte budget is
    enforced by accumulating full lines; we never emit a half ``<a>``
    tag, even on the last line we accept.
    """
    if not candidates:
        return (
            "🔎 По плану ничего не нашёл в поиске. "
            "Можно либо отменить, либо подтвердить — модель ответит "
            "из своих знаний без внешних ссылок."
        )
    by_step: dict[int, list[O.SourceCandidate]] = {}
    titles: dict[int, str] = {}
    for c in candidates:
        by_step.setdefault(c.step_idx, []).append(c)
        titles.setdefault(c.step_idx, c.step_title)

    head = f"<b>🔎 Найденные источники</b> — всего {len(candidates)}"
    tail = (
        "Нажми <b>Подтвердить</b>, чтобы начать чтение, "
        "или <b>Отменить</b>."
    )

    def _line_bytes(line: str) -> int:
        return len((line + "\n").encode("utf-8"))

    out: list[str] = [head, ""]
    used = _line_bytes(head) + _line_bytes("")
    truncation_marker = "\n…(список обрезан, остальные источники появятся в отчёте)"
    reserved_tail = (
        _line_bytes("") + _line_bytes(tail) + len(truncation_marker.encode("utf-8"))
    )
    truncated = False

    for idx in sorted(by_step):
        if truncated:
            break
        step_line = f"<b>Шаг {idx}.</b> {html.escape(titles[idx] or '')}"
        if used + _line_bytes(step_line) + reserved_tail > _BUBBLE_BYTE_BUDGET:
            truncated = True
            break
        out.append(step_line)
        used += _line_bytes(step_line)

        bucket = by_step[idx]
        shown = 0
        for c in bucket[:6]:
            host_raw = (c.url.split("/")[2] if "://" in c.url else c.url)[:60]
            url = html.escape(c.url, quote=True)
            host = html.escape(host_raw)
            title = html.escape((c.title or "")[:80])
            line = f"  • <a href=\"{url}\">{host}</a> — {title}"
            if used + _line_bytes(line) + reserved_tail > _BUBBLE_BYTE_BUDGET:
                truncated = True
                break
            out.append(line)
            used += _line_bytes(line)
            shown += 1
        if not truncated and len(bucket) > shown:
            extra = f"  …и ещё {len(bucket) - shown}"
            if used + _line_bytes(extra) + reserved_tail <= _BUBBLE_BYTE_BUDGET:
                out.append(extra)
                used += _line_bytes(extra)
        if not truncated:
            out.append("")
            used += _line_bytes("")

    if truncated:
        out.append(truncation_marker.lstrip("\n"))
    out.append("")
    out.append(tail)
    return "\n".join(out)


async def _typing_pulse(
    bot: Any, chat_id: int, stop: asyncio.Event,
) -> None:
    """Keep the «typing…» indicator on while research is working.
    Telegram clears the indicator after ~5s, so we re-send every 4s
    until the caller signals stop. Failures are swallowed — the
    pulse is purely cosmetic and shouldn't break the workflow."""
    while not stop.is_set():
        with suppress(Exception):
            await bot.send_chat_action(chat_id, "typing")
        with suppress(asyncio.TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=4.0)


async def _with_typing(
    message: Message, coro: Any, *, timeout_s: float = 180.0,
) -> Any:
    """Run *coro* while the «typing…» indicator pulses in the
    user's chat. Used to wrap each clarify-round LLM call so the
    user sees the bot is actually thinking, not stuck.

    Bounded by *timeout_s* — if the underlying LLM streaming hangs
    (a real failure mode we've observed), we'd rather raise
    ``asyncio.TimeoutError`` than leave the user staring at a
    perpetual «typing…» indicator."""
    bot = message.bot
    chat_id = message.chat.id
    stop = asyncio.Event()
    pulse = asyncio.create_task(_typing_pulse(bot, chat_id, stop))
    try:
        return await asyncio.wait_for(coro, timeout=timeout_s)
    finally:
        stop.set()
        with suppress(Exception):
            await pulse


def _render_plan(session: M.ResearchSessionState, summary: str = "") -> str:
    lines = ["<b>📋 План исследования</b>"]
    if summary:
        lines.append(f"<i>{summary}</i>")
    lines.append("")
    for i, step in enumerate(session.plan, 1):
        marker = {"pending": "▫️", "running": "⏳", "done": "✅", "failed": "⚠️"}.get(
            step.status, "▫️"
        )
        line = f"{marker} <b>{i}.</b> {step.title}"
        if step.description:
            line += f"\n      <i>{step.description}</i>"
        lines.append(line)
    lines.append("")
    lines.append(
        "Нажми <b>Подтвердить</b>, чтобы начать, "
        "<b>Изменить</b>, чтобы переписать план, "
        "или <b>Отменить</b>."
    )
    return "\n".join(lines)


# ── tenancy / settings ────────────────────────────────────────────────────


async def _resolve_runtime(
    tid: int, session_factory: Any, redis: Any,
) -> tuple[str, str | None, str]:
    """Return ``(user_tag, api_key, plan)``."""
    from kycai.llm.tenancy import get_user_key

    api_key: str | None = None
    plan = "free"
    try:
        async with session_factory() as session:
            user = await get_or_create_user(session, tid)
            api_key = await get_user_key(user)
            plan = await get_user_plan(session, redis, tid)
    except Exception as exc:  # noqa: BLE001
        log.warning("research.tenancy_failed", tid=tid, error=str(exc))
    return f"tg:{tid}", api_key, plan


# ── stop signals ──────────────────────────────────────────────────────────


_STOP_PHRASES = {
    "хватит", "достаточно", "ясно", "стоп", "stop", "ok",
    "понял", "поняла", "довольно", "/done",
}


def _is_stop_signal(text: str) -> bool:
    cleaned = (text or "").strip().lower()
    return cleaned in _STOP_PHRASES


# ── main router ───────────────────────────────────────────────────────────


def create_research_router() -> Router:
    router = Router(name="research")

    # ── /research-resume ─────────────────────────────────────────────

    @router.message(Command(commands=[
        "research_cancel", "research-cancel",
    ]))
    async def cmd_research_cancel(
        message: Message,
        state: FSMContext,
        session_factory: Any,
        redis: Any,
    ) -> None:
        """Hard-reset for a stuck research session: clears Redis
        keys, marks any DB row CANCELLED, signals any in-flight
        execute_plan loop, drops the FSM state. Usable from any
        FSM state — including stuck «🔎 Ищу источники» where the
        background task crashed silently."""
        tid: int = message.from_user.id  # type: ignore[union-attr]
        cancel_event = _CANCEL_EVENTS.pop(tid, None)
        if cancel_event is not None:
            cancel_event.set()
        session = await _load_session(redis, tid)
        if session is not None:
            with suppress(Exception):
                session.state = M.CANCELLED
                session.cancelled = True
                await _persist_finalize(
                    session_factory=session_factory,
                    session=session,
                    success=False,
                    error="cancelled by /research-cancel",
                )
                _, _, plan = await _resolve_runtime(
                    tid, session_factory, redis,
                )
                await _cleanup_temp(
                    session_factory=session_factory,
                    tid=tid, plan=plan,
                    session_id=session.session_id,
                )
        await _delete_session(redis, tid)
        await _delete_materials(redis, tid)
        await _delete_sources(redis, tid)
        await state.clear()
        await message.answer(
            "✖ Research-сессия отменена. "
            "<code>/research &lt;тема&gt;</code> чтобы начать заново.",
            parse_mode="HTML",
        )

    @router.message(Command(commands=["research_resume", "research-resume"]))
    async def cmd_resume(
        message: Message,
        state: FSMContext,
        session_factory: Any,
        redis: Any,
    ) -> None:
        tid: int = message.from_user.id  # type: ignore[union-attr]
        session = await _load_session(redis, tid)
        if session is None:
            await message.answer(
                "🔬 Нет сохранённой research-сессии для возобновления."
            )
            return

        if session.state == M.AWAITING_PLAN_APPROVAL:
            await state.set_state(ResearchFSM.awaiting_plan_approval)
            await message.answer(
                _render_plan(session, summary="Возобновлено"),
                parse_mode="HTML",
                reply_markup=_plan_kb(),
            )
            return

        if session.state == M.EXECUTING:
            materials = await _load_materials(redis, tid) or []
            done = sum(1 for s in session.plan if s.status == "done")
            total = len(session.plan)
            await state.set_state(ResearchFSM.executing)
            await message.answer(
                f"🔄 Возобновляю research — {done}/{total} шагов уже "
                "сделано. Продолжаю с прежней точки.",
            )
            asyncio.create_task(
                _execute_research(
                    tid=tid,
                    message=message,
                    state=state,
                    session_factory=session_factory,
                    redis=redis,
                    initial_materials=materials,
                )
            )
            return

        if session.state == M.AWAITING_FORMAT:
            materials = await _load_materials(redis, tid)
            if not materials:
                await message.answer(
                    "Материалы прежней сессии истекли. Запусти "
                    "<code>/research</code> заново.",
                    parse_mode="HTML",
                )
                await _delete_session(redis, tid)
                await state.clear()
                return
            await state.set_state(ResearchFSM.awaiting_format)
            await message.answer(
                "🔄 Возобновляю — выбери формат отчёта:",
                reply_markup=_format_kb(),
            )
            return

        await message.answer(
            f"🔬 Сессия в состоянии <code>{session.state}</code> — "
            "возобновлять нечего. <code>/research</code> для новой.",
            parse_mode="HTML",
        )

    # ── /research <question> ──────────────────────────────────────────

    @router.message(Command("research"))
    async def cmd_research(
        message: Message,
        command: CommandObject,
        state: FSMContext,
        session_factory: Any,
        redis: Any,
    ) -> None:
        tid: int = message.from_user.id  # type: ignore[union-attr]
        question = (command.args or "").strip()
        if not question:
            await message.answer(
                "<b>🔬 Research</b> — глубокое исследование с уточняющими "
                "вопросами, планом, поиском и финальным отчётом.\n\n"
                "Использование:\n"
                "<code>/research &lt;вопрос&gt;</code>\n\n"
                "Пример: <code>/research как изменилась динамика "
                "продаж электромобилей в Европе с 2023 по 2026?</code>",
                parse_mode="HTML",
            )
            return

        # 1. Plan-gate
        user_tag, api_key, plan = await _resolve_runtime(
            tid, session_factory, redis
        )
        if not has_research(plan):
            await message.answer(
                "🔬 Research доступен на тарифе <b>pro</b> и выше.",
                parse_mode="HTML",
            )
            return

        # 2. Quota-gate
        try:
            used, cap = await peek_quota(redis, tid, plan)
        except ResearchQuotaExceeded as exc:
            cap_text = "—" if exc.cap < 0 else str(exc.cap)
            await message.answer(
                f"🔬 Месячный лимит research исчерпан "
                f"({exc.used} / {cap_text}). "
                "Попробуй в начале следующего месяца.",
                parse_mode="HTML",
            )
            return

        # 3. Refuse if a session is already active.
        existing = await _load_session(redis, tid)
        if existing is not None and existing.state not in (
            M.COMPLETED, M.CANCELLED, M.FAILED,
        ):
            await message.answer(
                "🔬 У тебя уже идёт research-сессия. "
                "Отмени её через <code>/research-cancel</code> "
                "и начни заново.",
                parse_mode="HTML",
            )
            return

        await consume(redis, tid)

        # 4. Build session, persist, kick off clarify.
        session = M.ResearchSessionState(
            session_id=str(uuid.uuid4()),
            tid=tid,
            question=question,
        )
        await _save_session(redis, session)
        await _persist_create(
            session_factory=session_factory, tid=tid, session=session,
        )

        await message.answer(
            f"🔬 Принял. Уточняю: <i>{question[:300]}</i>\n"
            f"<i>Лимит уточнений — {M.MAX_CLARIFY_ROUNDS}, "
            f"можешь сказать «хватит» в любой момент.</i>",
            parse_mode="HTML",
        )

        try:
            reply = await _with_typing(message, O.start_session(
                session=session, user_id=user_tag, api_key=api_key,
            ))
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "research.start_failed", tid=tid, error=str(exc)
            )
            session.state = M.FAILED
            session.error = str(exc)
            await _persist_finalize(
                session_factory=session_factory,
                session=session,
                success=False,
                error=str(exc),
            )
            await _delete_session(redis, tid)
            await message.answer(
                "⚠️ Не удалось запустить research: " + str(exc)[:200]
            )
            return

        await _save_session(redis, session)

        if isinstance(reply, O.AskUser):
            await state.set_state(ResearchFSM.clarifying)
            await message.answer(
                f"❓ <b>Вопрос {reply.iteration}/{M.MAX_CLARIFY_ROUNDS}:</b> "
                f"{reply.question}",
                parse_mode="HTML",
            )
            return

        # PlanReady — render plan, await approval.
        await state.set_state(ResearchFSM.awaiting_plan_approval)
        await message.answer(
            _render_plan(session, summary=reply.summary),
            parse_mode="HTML",
            reply_markup=_plan_kb(),
        )

    # ── clarify state — receives the user's free-form answer ─────────

    @router.message(ResearchFSM.clarifying)
    async def on_clarify_answer(
        message: Message,
        state: FSMContext,
        session_factory: Any,
        redis: Any,
    ) -> None:
        tid: int = message.from_user.id  # type: ignore[union-attr]
        text = (message.text or "").strip()
        if not text:
            return

        session = await _load_session(redis, tid)
        if session is None:
            await state.clear()
            await message.answer(
                "Сессия истекла. Запусти заново <code>/research …</code>.",
                parse_mode="HTML",
            )
            return

        user_tag, api_key, _plan = await _resolve_runtime(
            tid, session_factory, redis
        )

        # User wants to stop clarifying — pass force_plan=True to the
        # orchestrator instead of padding ``session.clarify`` with
        # synthetic turns. The orchestrator switches to a "plan now"
        # system prompt and refuses to ask another question.
        force_plan = _is_stop_signal(text)

        try:
            reply = await _with_typing(message, O.add_clarification(
                session=session,
                user_reply=(
                    "(плана хватит, действуй)" if force_plan else text
                ),
                user_id=user_tag, api_key=api_key,
                force_plan=force_plan,
            ))
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "research.clarify_failed",
                tid=tid, error=str(exc),
            )
            await message.answer(
                "⚠️ Сбой при формировании плана: " + str(exc)[:200]
            )
            return

        await _save_session(redis, session)

        if isinstance(reply, O.AskUser):
            await message.answer(
                f"❓ <b>Вопрос {reply.iteration}/{M.MAX_CLARIFY_ROUNDS}:</b> "
                f"{reply.question}",
                parse_mode="HTML",
            )
            return

        # PlanReady
        await state.set_state(ResearchFSM.awaiting_plan_approval)
        await message.answer(
            _render_plan(session, summary=reply.summary),
            parse_mode="HTML",
            reply_markup=_plan_kb(),
        )

    # ── plan approval inline buttons ─────────────────────────────────

    @router.callback_query(F.data == "rsh:approve")
    async def on_plan_approve(
        callback: CallbackQuery,
        state: FSMContext,
        session_factory: Any,
        redis: Any,
    ) -> None:
        await callback.answer("Собираю источники…")
        if callback.message is None or callback.from_user is None:
            return
        tid = callback.from_user.id
        session = await _load_session(redis, tid)
        if session is None or not session.plan:
            await callback.message.answer(
                "Сессия истекла. <code>/research …</code> заново.",
                parse_mode="HTML",
            )
            return
        # Disable the plan keyboard.
        with suppress(Exception):
            await callback.message.edit_reply_markup(reply_markup=None)
        await state.set_state(ResearchFSM.awaiting_sources_approval)
        asyncio.create_task(
            _collect_and_show_sources(
                tid=tid,
                message=callback.message,
                state=state,
                session_factory=session_factory,
                redis=redis,
            )
        )

    @router.callback_query(F.data == "rsh:edit")
    async def on_plan_edit(
        callback: CallbackQuery, state: FSMContext, redis: Any,
    ) -> None:
        await callback.answer()
        if callback.message is None:
            return
        with suppress(Exception):
            await callback.message.edit_reply_markup(reply_markup=None)
        await state.set_state(ResearchFSM.awaiting_plan_edit)
        await callback.message.answer(
            "✏ Пришли новый план одним сообщением — каждая строка "
            "становится отдельным шагом. Можно вставить пункты "
            "<code>1. ...</code>, <code>- ...</code> или просто "
            "перечислить через перевод строки.",
            parse_mode="HTML",
        )

    @router.message(ResearchFSM.awaiting_plan_edit)
    async def on_plan_edit_text(
        message: Message,
        state: FSMContext,
        session_factory: Any,
        redis: Any,
    ) -> None:
        tid: int = message.from_user.id  # type: ignore[union-attr]
        free_form = (message.text or "").strip()
        if not free_form:
            return
        session = await _load_session(redis, tid)
        if session is None:
            await state.clear()
            await message.answer(
                "Сессия истекла. <code>/research …</code> заново.",
                parse_mode="HTML",
            )
            return
        new_plan = O.replace_plan(session=session, free_form=free_form)
        await _save_session(redis, session)
        await state.set_state(ResearchFSM.awaiting_plan_approval)
        await message.answer(
            _render_plan(session, summary="Новый план"),
            parse_mode="HTML",
            reply_markup=_plan_kb(),
        )
        if not new_plan:
            await message.answer(
                "⚠️ Пустой план. Оставлен прежний — нажми "
                "Подтвердить или Изменить ещё раз."
            )

    @router.callback_query(F.data == "rsh:src:approve")
    async def on_sources_approve(
        callback: CallbackQuery,
        state: FSMContext,
        session_factory: Any,
        redis: Any,
    ) -> None:
        """Phase F.7 — user signed off on the candidate URL list;
        kick off the actual fetch+synthesis run with that list
        pinned so the orchestrator skips its own ``web_search``."""
        await callback.answer("Запускаю чтение…")
        if callback.message is None or callback.from_user is None:
            return
        tid = callback.from_user.id
        sources = await _load_sources(redis, tid) or []
        pre_map: dict[int, list[dict[str, Any]]] = {}
        for s in sources:
            pre_map.setdefault(s.step_idx, []).append({
                "url": s.url,
                "title": s.title,
                "snippet": s.snippet,
            })
        with suppress(Exception):
            await callback.message.edit_reply_markup(reply_markup=None)
        await state.set_state(ResearchFSM.executing)
        asyncio.create_task(
            _execute_research(
                tid=tid,
                message=callback.message,
                state=state,
                session_factory=session_factory,
                redis=redis,
                pre_searched_sources=pre_map or None,
            )
        )

    @router.callback_query(F.data == "rsh:cancel")
    async def on_cancel(
        callback: CallbackQuery,
        state: FSMContext,
        session_factory: Any,
        redis: Any,
    ) -> None:
        await callback.answer("Отменено.")
        if callback.from_user is None or callback.message is None:
            return
        tid = callback.from_user.id
        session = await _load_session(redis, tid)
        plan = "free"
        if session is not None:
            session.state = M.CANCELLED
            session.cancelled = True
            await _persist_finalize(
                session_factory=session_factory,
                session=session,
                success=False,
                error="cancelled by user",
            )
            _, _, plan = await _resolve_runtime(
                tid, session_factory, redis,
            )
            await _cleanup_temp(
                session_factory=session_factory,
                tid=tid, plan=plan, session_id=session.session_id,
            )
        await _delete_session(redis, tid)
        await _delete_materials(redis, tid)
        await _delete_sources(redis, tid)
        await state.clear()
        with suppress(Exception):
            await callback.message.edit_reply_markup(reply_markup=None)
        await callback.message.answer("✖ Research отменён.")

    @router.callback_query(F.data == "rsh:stop")
    async def on_stop(
        callback: CallbackQuery, state: FSMContext, redis: Any,
    ) -> None:
        await callback.answer("Останавливаю текущий шаг…")
        if callback.from_user is None:
            return
        tid = callback.from_user.id
        ev = _CANCEL_EVENTS.get(tid)
        if ev is not None:
            ev.set()

    # ── format selection ─────────────────────────────────────────────

    @router.callback_query(F.data.startswith("rsh:fmt:"))
    async def on_format(
        callback: CallbackQuery,
        state: FSMContext,
        session_factory: Any,
        redis: Any,
    ) -> None:
        await callback.answer()
        if callback.from_user is None or callback.message is None:
            return
        fmt = callback.data.split(":", 2)[-1]   # type: ignore[union-attr]
        if fmt not in ("docx", "md", "txt", "pdf"):
            return
        with suppress(Exception):
            await callback.message.edit_reply_markup(reply_markup=None)

        tid = callback.from_user.id
        session = await _load_session(redis, tid)
        if session is None:
            await callback.message.answer(
                "Сессия истекла. <code>/research …</code> заново.",
                parse_mode="HTML",
            )
            return
        materials = await _load_materials(redis, tid)
        if not materials:
            await callback.message.answer(
                "⚠️ Материалы истекли. Запусти заново."
            )
            return
        session.delivery_format = fmt
        session.state = M.DELIVERING
        await _save_session(redis, session)

        user_tag, api_key, _plan = await _resolve_runtime(
            tid, session_factory, redis
        )

        await callback.message.answer(
            "✍️ Собираю отчёт…", parse_mode="HTML",
        )
        try:
            # Synthesis renders 5-15k Russian words via the reasoning
            # model and may run an extend-pass for length-rescue. The
            # default 180 s ceiling on _with_typing trips for big plans
            # (76 cards × 10 steps observed at exactly 180 s →
            # asyncio.TimeoutError with empty str(exc), surfacing as
            # «⚠️ Сбой при сборке отчёта: » with nothing after).
            # 900 s = 15 min is comfortable headroom for any plausible
            # report; the typing-indicator pulse keeps the chat alive.
            md = await _with_typing(callback.message, O.synthesise_report(
                session=session,
                materials=materials,
                user_id=user_tag,
                api_key=api_key,
            ), timeout_s=900.0)
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "research.synth_failed",
                tid=tid,
                error_type=type(exc).__name__,
                error=str(exc),
            )
            # asyncio.TimeoutError stringifies to empty; surface a
            # readable cause so the user doesn't see a bare colon.
            cause = str(exc)[:200] or type(exc).__name__
            await callback.message.answer(
                "⚠️ Сбой при сборке отчёта: " + cause
            )
            session.state = M.FAILED
            session.error = str(exc)
            await _persist_finalize(
                session_factory=session_factory,
                session=session, success=False, error=str(exc),
            )
            # Cleanup parity with the success path (see ~line 1176):
            # without this the synth-fail path used to leave the
            # session's ``temp:research:<sid>`` notes alive in the
            # vault, accumulating ~20–80 orphan notes per failed run.
            _, _, plan = await _resolve_runtime(
                tid, session_factory, redis,
            )
            await _cleanup_temp(
                session_factory=session_factory,
                tid=tid, plan=plan, session_id=session.session_id,
            )
            await _delete_session(redis, tid)
            await _delete_materials(redis, tid)
            await _delete_sources(redis, tid)
            await state.clear()
            return

        # Polished title comes from the clarify model (P7) — falls
        # back to the raw question if the upstream JSON didn't carry
        # report_title (older sessions from before the refactor).
        # ГОСТ mode prefers the user-typed full title from the
        # formatting_meta dict.
        polished = (session.report_title or "").strip()
        if session.formatting_meta:
            gost_topic = (
                session.formatting_meta.get("topic_full") or ""
            ).strip()
            if gost_topic:
                polished = gost_topic
        title = polished or session.question[:80]
        try:
            payload = build_file(fmt, content=md, title=title)
        except FileBuildError as exc:
            await callback.message.answer(
                "⚠️ Не удалось собрать файл: " + str(exc)[:200]
            )
            return

        # Slugify for the filename — keep Cyrillic / Latin / digits,
        # collapse whitespace to underscores, drop punctuation. Cap
        # at 80 chars to stay well within the typical filesystem
        # limit of 255 even with the format suffix.
        slug = re.sub(r"[^\w\s-]", "", title, flags=re.UNICODE)
        slug = re.sub(r"\s+", "_", slug.strip())
        slug = slug[:80] or "research"

        try:
            await callback.message.answer_document(
                BufferedInputFile(
                    payload, filename=f"{slug}.{fmt}"
                ),
                caption=f"🔬 <b>{title}</b>",
                parse_mode="HTML",
            )
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "research.deliver_failed", tid=tid, error=str(exc)
            )
            await callback.message.answer(
                "⚠️ Не удалось отправить файл."
            )

        session.state = M.COMPLETED
        await _persist_finalize(
            session_factory=session_factory,
            session=session, success=True, error=None,
        )
        # Wipe temp scratch (vault + cloud) and Redis caches.
        _, _, plan = await _resolve_runtime(tid, session_factory, redis)
        await _cleanup_temp(
            session_factory=session_factory,
            tid=tid, plan=plan, session_id=session.session_id,
        )
        await _delete_session(redis, tid)
        await _delete_materials(redis, tid)
        await _delete_sources(redis, tid)
        await state.clear()

    return router


# ── execution coroutine ──────────────────────────────────────────────────

# Per-user cancel events for the running ``execute_plan`` loop. Stored
# in-process; the inline ⛔ button writes to them. A bot restart loses
# the running task entirely, but ``MaterialsCheckpoint`` events
# persist progress to Redis so ``/research-resume`` can pick up.
_CANCEL_EVENTS: dict[int, asyncio.Event] = {}


async def _collect_and_show_sources(
    *,
    tid: int,
    message: Message,
    state: FSMContext,
    session_factory: Any,
    redis: Any,
) -> None:
    """Phase F.7 — between plan-approve and execute-start, run
    ``web_search`` for every step and surface the candidate URL
    list to the user for veto. Runs the typing-pulse so the
    «typing…» indicator stays on for the duration. Wrapped in a
    broad try so a silent crash doesn't leave the user staring at a
    perpetual «🔎 Ищу источники…» bubble."""
    log.info("research.collect_sources.start", tid=tid)
    bubble = None
    try:
        session = await _load_session(redis, tid)
        if session is None or not session.plan:
            log.warning("research.collect_sources.no_session", tid=tid)
            with suppress(Exception):
                await message.answer(
                    "Сессия истекла. <code>/research …</code> заново.",
                    parse_mode="HTML",
                )
            return
        bubble = await message.answer("🔎 Ищу источники по плану…")

        bot = message.bot
        chat_id = message.chat.id
        stop = asyncio.Event()
        pulse = asyncio.create_task(_typing_pulse(bot, chat_id, stop))

        sources: list[O.SourceCandidate] = []
        try:
            sources = await O.collect_sources_for_plan(
                plan=session.plan,
                anchor=session.search_anchor or session.question,
                entities=session.entities,
                target_sources=session.target_sources,
            )
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "research.collect_sources.failed",
                tid=tid, error=str(exc),
            )
        finally:
            stop.set()
            with suppress(Exception):
                await pulse

        log.info(
            "research.collect_sources.done",
            tid=tid, found=len(sources),
        )
        await _save_sources(redis, tid, sources)

        text = _render_sources(sources)
        try:
            await bubble.edit_text(
                text,
                reply_markup=_sources_kb(),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
            log.info(
                "research.collect_sources.bubble_updated",
                tid=tid, length=len(text),
            )
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "research.collect_sources.bubble_failed",
                tid=tid, error=str(exc), length=len(text),
            )
            # Plaintext fallback — entity tags may have been mal-formed.
            with suppress(Exception):
                await message.answer(
                    f"⚠️ Не смог отрендерить список источников ({exc}). "
                    f"Найдено {len(sources)}. Подтверди, чтобы начать.",
                    reply_markup=_sources_kb(),
                )
    except Exception as exc:  # noqa: BLE001
        log.exception(
            "research.collect_sources.crashed",
            tid=tid, error=str(exc),
        )
        with suppress(Exception):
            target = bubble or message
            await target.answer(
                f"⚠️ Не смог собрать источники: {exc}\n"
                "Попробуй <code>/research</code> ещё раз.",
                parse_mode="HTML",
            )


async def _execute_research(
    *,
    tid: int,
    message: Message,
    state: FSMContext,
    session_factory: Any,
    redis: Any,
    initial_materials: list[dict[str, Any]] | None = None,
    pre_searched_sources: dict[int, list[dict[str, Any]]] | None = None,
) -> None:
    """Background driver for the execution phase. Streams progress
    into the chat and persists incremental materials to Redis after
    every step so a bot restart followed by ``/research-resume`` can
    pick up without re-running completed steps."""
    user_tag, api_key, plan = await _resolve_runtime(
        tid, session_factory, redis
    )
    session = await _load_session(redis, tid)
    if session is None:
        return

    cancel_event = asyncio.Event()
    _CANCEL_EVENTS[tid] = cancel_event

    bubble = await message.answer(
        "🚀 Стартую…",
        reply_markup=_stop_kb(),
    )

    # Phase F.7 — keep the «typing…» chat-action alive for the
    # duration of the run so the user sees activity during the
    # multi-second LLM / web_fetch waits.
    bot = message.bot
    chat_id = message.chat.id
    typing_stop = asyncio.Event()
    typing_task = asyncio.create_task(_typing_pulse(bot, chat_id, typing_stop))

    materials: list[dict[str, Any]] = list(initial_materials or [])
    last_render_lines: list[str] = []
    error: str | None = None

    try:
        async for ev in O.execute_plan(
            session=session,
            user_id=user_tag,
            api_key=api_key,
            redis=redis,
            cancel_event=cancel_event,
            session_factory=session_factory,
            plan=plan,
            initial_materials=materials,
            pre_searched_sources=pre_searched_sources,
        ):
            if isinstance(ev, O.ProgressEvent):
                last_render_lines.append(ev.message)
                last_render_lines = last_render_lines[-12:]
                with suppress(Exception):
                    await bubble.edit_text(
                        "\n".join(last_render_lines),
                        reply_markup=_stop_kb(),
                    )
                await _save_session(redis, session)
                continue
            if isinstance(ev, O.MaterialsCheckpoint):
                materials = ev.materials
                await _save_materials(redis, tid, materials)
                await _save_session(redis, session)
                continue
            if isinstance(ev, O.ExecutionDone):
                materials = ev.materials
                error = ev.error
                break
    except Exception as exc:  # noqa: BLE001
        error = str(exc)
        log.warning("research.execution_failed", tid=tid, error=error)
    finally:
        typing_stop.set()
        with suppress(Exception):
            await typing_task

    _CANCEL_EVENTS.pop(tid, None)
    with suppress(Exception):
        await _delete_sources(redis, tid)

    with suppress(Exception):
        await bubble.edit_reply_markup(reply_markup=None)

    if error == "cancelled":
        await message.answer("⛔ Research остановлен пользователем.")
        await _persist_finalize(
            session_factory=session_factory,
            session=session, success=False, error="cancelled",
        )
        await _cleanup_temp(
            session_factory=session_factory,
            tid=tid, plan=plan, session_id=session.session_id,
        )
        await _delete_session(redis, tid)
        await _delete_materials(redis, tid)
        await _delete_sources(redis, tid)
        await state.clear()
        return

    if error or not materials:
        await message.answer(
            "⚠️ Research не дал результатов: "
            + (error or "пустые материалы")[:200]
        )
        session.state = M.FAILED
        session.error = error or "empty materials"
        await _persist_finalize(
            session_factory=session_factory,
            session=session, success=False, error=session.error,
        )
        await _cleanup_temp(
            session_factory=session_factory,
            tid=tid, plan=plan, session_id=session.session_id,
        )
        await _delete_session(redis, tid)
        await _delete_materials(redis, tid)
        await _delete_sources(redis, tid)
        await state.clear()
        return

    await _save_materials(redis, tid, materials)
    session.state = M.AWAITING_FORMAT
    await _save_session(redis, session)
    await state.set_state(ResearchFSM.awaiting_format)
    await message.answer(
        "✅ Все шаги выполнены. В каком формате прислать отчёт?",
        reply_markup=_format_kb(),
    )


__all__ = ["create_research_router"]
