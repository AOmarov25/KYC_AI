"""Telegram handlers for /onionKyc — darknet OSINT pipeline.

Phase 27, 2026-04-27. Tier-gated to Max Enterprise + admin only.
Three commands:

  /onionKyc <query>          ← stage 1, search across 12+ engines
  /onionKyc_dive <url>       ← stage 2, fetch + LLM analysis
  /onionKyc_map  <url> [d]   ← stage 3 (lands in C4), site link tree

Each command runs through:
  1. tier gate
  2. content-filter precheck on the query / URL
  3. confirmation step (inline keyboard) — explicit user opt-in
  4. HTTP call to kyc-onion via :class:`OnionKycClient`
  5. structured Telegram reply (markdown + inline keyboard)
  6. audit log (lands in C5 once cloud_call_log columns added)
"""

from __future__ import annotations

import asyncio
import re
from typing import Any
from urllib.parse import urlparse

import structlog
from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from kycai.db.queries import get_user_plan
from kycai.onion.audit import persist_dive_to_vault, record_call
from kycai.onion.client import (
    MapResult,
    OnionKycClient,
    OnionKycError,
    OnionKycTimeout,
    OnionKycUnavailable,
    SearchHit,
)
from kycai.onion.content_filter import is_query_blocked, redact

log = structlog.get_logger(__name__)


# Tiers that may use /onionKyc. Mirrors the cloud / research tier
# gate — this is a power-user / admin feature.
_ALLOWED_TIERS: frozenset[str] = frozenset({"zeroclaw", "enterprise", "admin"})

_REFUSAL_TIER = (
    "🛡 /onionKyc — даркнет-OSINT через Tor. Доступен только Max "
    "Enterprise и admin тарифам.\n\n"
    "Узнать о тарифах: /pricing"
)

_REFUSAL_BLOCKED_QUERY = (
    "🛡 Запрос содержит элементы, попадающие под hard-block "
    "(категория: <code>{category}</code>).\n\n"
    "Hard-block охватывает только узкие красные категории — CSAM "
    "и явный найм убийц. Threat-intel / OSINT по ransomware / data "
    "leaks / vulnerabilities в hard-block НЕ входят — переформулируйте."
)


# ── FSM state for confirmation step ─────────────────────────────────────────


class OnionKycStates(StatesGroup):
    awaiting_confirm = State()


# ── Inline keyboards ────────────────────────────────────────────────────────


def _confirm_kb(action: str, payload: str) -> InlineKeyboardMarkup:
    """Yes / No keyboard. Callback data format:
    ``onkyc:<action>:<short_payload>``  (Telegram caps at 64 bytes)
    """
    safe_payload = (payload or "")[:50]
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ Подтвердить",
                    callback_data=f"onkyc:{action}:y",
                ),
                InlineKeyboardButton(
                    text="❌ Отмена",
                    callback_data="onkyc:cancel:n",
                ),
            ]
        ]
    )


def _results_kb(hits: list[SearchHit]) -> InlineKeyboardMarkup:
    """Up to 10 inline buttons — one per hit — that fire /onionKyc_dive
    on the selected URL. Numbers match the textual list above."""
    rows = []
    for i, h in enumerate(hits[:10], start=1):
        # Truncated callback_data — we look up the URL by index from
        # a per-user cached SearchHit list (in FSM data) to avoid
        # the 64-byte callback_data limit.
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"🔎 #{i} — погрузиться",
                    callback_data=f"onkyc:dive:{i}",
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text="❌ Закрыть", callback_data="onkyc:cancel:n"
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ── Helpers ─────────────────────────────────────────────────────────────────


_ONION_URL_RE = re.compile(
    r"^https?://[a-z2-7]{16,56}\.onion(?:/.*)?$", re.IGNORECASE
)


def _is_onion_url(url: str) -> bool:
    return bool(_ONION_URL_RE.match(url.strip()))


async def _resolve_plan(session_factory: Any, redis: Any, tid: int) -> str:
    try:
        async with session_factory() as session:
            return await get_user_plan(session, redis, tid)
    except Exception as exc:  # noqa: BLE001
        log.warning("onkyc.plan_lookup_failed", tid=tid, error=str(exc))
        return "free"


async def _resolve_user_uuid(session_factory: Any, tid: int):
    """Look up the internal user UUID for the audit log. ``None`` on
    failure — the audit row falls back to telegram_id-only."""
    try:
        from kycai.profile.service import get_or_create_user

        async with session_factory() as session:
            user = await get_or_create_user(session, tid)
            return user.id
    except Exception as exc:  # noqa: BLE001
        log.warning("onkyc.user_uuid_lookup_failed", tid=tid, error=str(exc))
        return None


def _format_search_results(query: str, hits: list[SearchHit]) -> str:
    if not hits:
        return (
            f"🔍 По запросу <code>{_html_escape(query)}</code> ничего "
            "не найдено. Попробуйте другие ключевые слова или язык."
        )
    parts = [f"🧅 <b>onionKyc</b> — найдено {len(hits)} результатов:\n"]
    for i, h in enumerate(hits[:10], start=1):
        title = _html_escape(h.title or "(без названия)")[:120]
        url = _html_escape(h.url)[:200]
        snippet = _html_escape(h.snippet or "")[:200]
        parts.append(
            f"<b>#{i}</b> [{_html_escape(h.engine)}] <b>{title}</b>\n"
            f"<code>{url}</code>"
        )
        if snippet:
            parts.append(f"<i>{snippet}</i>")
        parts.append("")
    parts.append(
        "Нажмите кнопку ниже чтобы погрузиться в один из результатов "
        "(или отправьте <code>/onionKyc_dive &lt;url&gt;</code> вручную)."
    )
    return "\n".join(parts)


def _html_escape(s: str) -> str:
    return (
        (s or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


async def _send_html_chunked(
    message: Message,
    header: str,
    body_html: str,
    wrap_in_pre: bool = False,
    chunk_size: int = 3500,
) -> None:
    """Send already-HTML-escaped body in Telegram-safe chunks (≤ 4096).

    The first chunk is prefixed with ``header``. Each subsequent chunk
    is wrapped in ``<pre>...</pre>`` if ``wrap_in_pre`` is set, so a
    pre-formatted block can survive being split. ``parse_mode='HTML'``
    is applied unconditionally.
    """
    text = body_html or ""
    if not text:
        return
    first = True
    for start in range(0, len(text), chunk_size):
        chunk = text[start : start + chunk_size]
        if wrap_in_pre and not first:
            chunk = "<pre>" + chunk + "</pre>"
        payload = (header + chunk) if first else chunk
        first = False
        await message.answer(
            payload, parse_mode="HTML", disable_web_page_preview=True,
        )


# ── Router factory ──────────────────────────────────────────────────────────


def create_onion_router() -> Router:
    """Returns the ``onion`` aiogram Router.

    Registered in ``bot.py`` BEFORE the main message router so the
    /onionKyc commands aren't gobbled by the catch-all text handler.
    """
    router = Router(name="onion")

    @router.message(Command("onionKyc", ignore_case=True))
    async def onion_kyc_search(
        message: Message,
        state: FSMContext,
        session_factory: Any,
        redis: Any,
        **_: Any,
    ) -> None:
        if message.from_user is None:
            return
        tid = message.from_user.id
        plan = await _resolve_plan(session_factory, redis, tid)
        if plan not in _ALLOWED_TIERS:
            await message.answer(_REFUSAL_TIER, parse_mode="HTML")
            return

        # Strip ``/onionKyc`` prefix (case-insensitive) and trim.
        raw = message.text or ""
        m = re.match(r"^/onionKyc\s+(.+)$", raw, re.IGNORECASE)
        if not m:
            await message.answer(
                "🧅 Использование:\n\n"
                "<code>/onionKyc &lt;запрос&gt;</code>  — поиск\n"
                "<code>/onionKyc_dive &lt;url&gt;</code> — глубокий fetch\n"
                "<code>/onionKyc_map &lt;url&gt; [depth=2]</code> — карта сайта\n\n"
                "Пример: <code>/onionKyc ransomware groups 2026</code>",
                parse_mode="HTML",
            )
            return
        query = m.group(1).strip()

        # Hard-block gate.
        blocked, category = is_query_blocked(query)
        if blocked:
            log.warning(
                "onkyc.query_blocked",
                tid=tid,
                category=category,
                query_preview=query[:80],
            )
            user_uuid = await _resolve_user_uuid(session_factory, tid)
            await record_call(
                session_factory, user_id=user_uuid, telegram_id=tid,
                action="search", query=query,
                blocked_categories=[category] if category else [],
                status="blocked",
            )
            await message.answer(
                _REFUSAL_BLOCKED_QUERY.format(category=category),
                parse_mode="HTML",
            )
            return

        # Stash query in FSM and ask for confirmation.
        await state.set_state(OnionKycStates.awaiting_confirm)
        await state.update_data(action="search", query=query, plan=plan)
        await message.answer(
            "⚠️ <b>Запрос в Tor / darknet</b>\n\n"
            "• Контент НЕ фильтруется на легальность (только CSAM / "
            "hitman hard-block)\n"
            "• Результат может содержать чувствительный контент\n\n"
            f"Запрос: <code>{_html_escape(query)}</code>\n\n"
            "Подтвердить?",
            parse_mode="HTML",
            reply_markup=_confirm_kb("search", query),
        )

    @router.message(Command("onionKyc_dive", ignore_case=True))
    async def onion_kyc_dive(
        message: Message,
        state: FSMContext,
        session_factory: Any,
        redis: Any,
        **_: Any,
    ) -> None:
        if message.from_user is None:
            return
        tid = message.from_user.id
        plan = await _resolve_plan(session_factory, redis, tid)
        if plan not in _ALLOWED_TIERS:
            await message.answer(_REFUSAL_TIER, parse_mode="HTML")
            return

        raw = message.text or ""
        m = re.match(r"^/onionKyc_dive\s+(\S+)\s*$", raw, re.IGNORECASE)
        if not m:
            await message.answer(
                "🧅 <code>/onionKyc_dive &lt;url&gt;</code> — нужен один "
                "URL. Поддерживаются http/https и .onion.",
                parse_mode="HTML",
            )
            return
        url = m.group(1).strip()
        if not (url.startswith("http://") or url.startswith("https://")):
            await message.answer(
                "🧅 URL должен начинаться с <code>http://</code> или "
                "<code>https://</code>.",
                parse_mode="HTML",
            )
            return

        await state.set_state(OnionKycStates.awaiting_confirm)
        await state.update_data(action="dive", url=url, plan=plan)
        await message.answer(
            "⚠️ <b>Глубокий fetch + LLM-анализ через Tor</b>\n\n"
            f"URL: <code>{_html_escape(url)}</code>\n"
            f"Тип: {'.onion' if _is_onion_url(url) else 'clearnet via Tor'}\n\n"
            "Это операция через Tor (медленно, до 10 минут). "
            "Подтвердить?",
            parse_mode="HTML",
            reply_markup=_confirm_kb("dive", url[:50]),
        )

    @router.message(Command("onionKyc_map", ignore_case=True))
    async def onion_kyc_map(
        message: Message,
        state: FSMContext,
        session_factory: Any,
        redis: Any,
        **_: Any,
    ) -> None:
        if message.from_user is None:
            return
        tid = message.from_user.id
        plan = await _resolve_plan(session_factory, redis, tid)
        if plan not in _ALLOWED_TIERS:
            await message.answer(_REFUSAL_TIER, parse_mode="HTML")
            return

        raw = message.text or ""
        # ``/onionKyc_map <url> [depth]`` — depth defaults to 2.
        m = re.match(
            r"^/onionKyc_map\s+(\S+)(?:\s+(\d+))?\s*$", raw, re.IGNORECASE
        )
        if not m:
            await message.answer(
                "🧅 <code>/onionKyc_map &lt;url&gt; [depth=2]</code>\n\n"
                "Строит карту ссылок сайта (BFS, глубина 1-4). "
                "По умолчанию depth=2, max 100 страниц.",
                parse_mode="HTML",
            )
            return
        url = m.group(1).strip()
        try:
            depth = int(m.group(2)) if m.group(2) else 2
        except ValueError:
            depth = 2
        depth = max(1, min(4, depth))

        if not (url.startswith("http://") or url.startswith("https://")):
            await message.answer(
                "🧅 URL должен начинаться с <code>http://</code> или "
                "<code>https://</code>.",
                parse_mode="HTML",
            )
            return

        await state.set_state(OnionKycStates.awaiting_confirm)
        await state.update_data(action="map", url=url, depth=depth, plan=plan)
        await message.answer(
            "⚠️ <b>Карта сайта через Tor (BFS)</b>\n\n"
            f"URL: <code>{_html_escape(url)}</code>\n"
            f"Глубина: <code>{depth}</code> · max страниц: <code>100</code>\n"
            f"Тип: {'.onion' if _is_onion_url(url) else 'clearnet via Tor'}\n\n"
            "Crawl может занять 10–20 минут на медленных hidden services. "
            "Подтвердить?",
            parse_mode="HTML",
            reply_markup=_confirm_kb("map", url[:50]),
        )

    @router.callback_query(F.data.startswith("onkyc:"))
    async def onion_kyc_callback(
        cb: CallbackQuery,
        state: FSMContext,
        session_factory: Any,
        redis: Any,
        **kw: Any,
    ) -> None:
        if cb.data is None or cb.message is None:
            return
        tid = cb.from_user.id if cb.from_user else 0
        parts = cb.data.split(":", 2)
        if len(parts) < 2:
            return
        _, action = parts[0], parts[1]

        if action == "cancel":
            await state.clear()
            await cb.message.edit_text("❌ Отменено.")
            await cb.answer()
            return

        if action == "search":
            data = await state.get_data()
            query = data.get("query") or ""
            await state.clear()
            await cb.message.edit_text(
                f"🔍 Ищу в darknet: <code>{_html_escape(query)}</code>...",
                parse_mode="HTML",
            )
            await cb.answer()

            user_uuid = await _resolve_user_uuid(session_factory, tid)
            client = OnionKycClient()
            try:
                hits = await client.investigate(query, max_engines=8)
            except OnionKycUnavailable as exc:
                await record_call(
                    session_factory, user_id=user_uuid, telegram_id=tid,
                    action="search", query=query, status="error",
                    error=type(exc).__name__,
                )
                await cb.message.answer(
                    "🛡 kyc-onion / Tor сейчас недоступен — попробуйте "
                    f"через 1-2 минуты.\n\n<i>{_html_escape(str(exc))[:200]}</i>",
                    parse_mode="HTML",
                )
                return
            except OnionKycTimeout:
                await record_call(
                    session_factory, user_id=user_uuid, telegram_id=tid,
                    action="search", query=query, status="timeout",
                )
                await cb.message.answer(
                    "⏱ Поиск занял слишком много времени. Попробуйте "
                    "более узкий запрос."
                )
                return
            except OnionKycError as exc:
                await record_call(
                    session_factory, user_id=user_uuid, telegram_id=tid,
                    action="search", query=query, status="error",
                    error=type(exc).__name__,
                )
                await cb.message.answer(
                    f"⚠️ Ошибка поиска: <code>{_html_escape(str(exc))[:300]}</code>",
                    parse_mode="HTML",
                )
                return

            # Stash hits for inline-keyboard dive.
            await state.update_data(
                hits=[
                    {"url": h.url, "title": h.title, "engine": h.engine}
                    for h in hits[:10]
                ]
            )
            await cb.message.answer(
                _format_search_results(query, hits),
                parse_mode="HTML",
                reply_markup=_results_kb(hits) if hits else None,
                disable_web_page_preview=True,
            )
            await record_call(
                session_factory, user_id=user_uuid, telegram_id=tid,
                action="search", query=query, hit_count=len(hits),
                status="success",
            )
            log.info(
                "onkyc.search.success",
                tid=tid,
                query_preview=query[:80],
                hits=len(hits),
            )
            return

        # ``onkyc:dive:<idx>`` (idx is a digit) — pick from search results.
        # MUST come before the ``action == "dive"`` confirm-flow branch
        # because both share the action key; we discriminate on the
        # third segment (``y`` = confirm, digit = pick).
        if action == "dive" and len(parts) == 3 and parts[2].isdigit():
            try:
                idx = int(parts[2])
            except ValueError:
                await cb.answer("Bad index.")
                return
            data = await state.get_data()
            hits = data.get("hits") or []
            plan = data.get("plan") or "free"
            if not (1 <= idx <= len(hits)):
                await cb.answer("Result index out of range.")
                return
            url = hits[idx - 1].get("url", "")
            await cb.answer()
            await cb.message.answer(
                f"🌐 Погружаюсь в #{idx}: <code>{_html_escape(url)}</code>\n"
                "<i>(может занять до 10 минут)</i>",
                parse_mode="HTML",
            )
            await _do_dive(
                cb.message, url, session_factory, tid, plan
            )
            return

        if action == "dive":
            data = await state.get_data()
            url = data.get("url") or ""
            plan = data.get("plan") or "free"
            if not url:
                await cb.answer("Сессия истекла, нажмите команду заново.")
                return
            await state.clear()
            await cb.message.edit_text(
                f"🌐 Погружаюсь: <code>{_html_escape(url)}</code>\n"
                f"<i>(может занять до 10 минут)</i>",
                parse_mode="HTML",
            )
            await cb.answer()
            await _do_dive(
                cb.message, url, session_factory, tid, plan
            )
            return

        if action == "map":
            data = await state.get_data()
            url = data.get("url") or ""
            depth = int(data.get("depth") or 2)
            if not url:
                await cb.answer("Сессия истекла, нажмите команду заново.")
                return
            await state.clear()
            await cb.message.edit_text(
                f"🗺 Строю карту: <code>{_html_escape(url)}</code> "
                f"(depth={depth})\n"
                "<i>(может занять до 20 минут)</i>",
                parse_mode="HTML",
            )
            await cb.answer()
            await _do_map(cb.message, url, depth, session_factory, tid)
            return

        await cb.answer("Unknown action.")

    return router


async def _do_dive(
    message: Message,
    url: str,
    session_factory: Any,
    telegram_id: int,
    plan: str,
) -> None:
    """Run /dive against kyc-onion and post a structured reply.

    Handles all kyc-onion errors with user-visible messages. Applies
    the content_filter.redact() pass to fetched body before showing
    snippets to the user (the LLM analysis already saw raw content
    inside kyc-onion — that's a known acceptance and matches the
    operator's "no Llama-Guard" decision).

    On success: writes one ``onion_call_log`` audit row and persists
    the result as an immutable note under the user's ``wiki-sources``
    folder (Karpathy LLM-Wiki raw layer, Phase 26A).
    """
    is_onion = _is_onion_url(url)
    user_uuid = await _resolve_user_uuid(session_factory, telegram_id)
    client = OnionKycClient()
    try:
        result = await client.dive(url, with_analysis=True)
    except OnionKycUnavailable as exc:
        await record_call(
            session_factory, user_id=user_uuid, telegram_id=telegram_id,
            action="dive", url=url, is_onion_url=is_onion,
            status="error", error=type(exc).__name__,
        )
        await message.answer(
            f"🛡 kyc-onion недоступен: <code>{_html_escape(str(exc))[:200]}</code>",
            parse_mode="HTML",
        )
        return
    except OnionKycTimeout:
        await record_call(
            session_factory, user_id=user_uuid, telegram_id=telegram_id,
            action="dive", url=url, is_onion_url=is_onion, status="timeout",
        )
        await message.answer("⏱ Сайт не ответил за 10 минут — пропустил.")
        return
    except OnionKycError as exc:
        await record_call(
            session_factory, user_id=user_uuid, telegram_id=telegram_id,
            action="dive", url=url, is_onion_url=is_onion,
            status="error", error=type(exc).__name__,
        )
        await message.answer(
            f"⚠️ Ошибка fetch: <code>{_html_escape(str(exc))[:300]}</code>",
            parse_mode="HTML",
        )
        return

    # Hard-block redaction on the body before showing it in chat.
    scrubbed_content, fired_categories = redact(result.content or "")
    if fired_categories:
        log.warning(
            "onkyc.dive.content_blocked",
            url=url[:120],
            categories=fired_categories,
        )

    # Persist to vault as immutable wiki-source. Failure logged but
    # not propagated — the chat reply is the user-visible artefact.
    note_slug: str | None = None
    if user_uuid is not None:
        note_slug = await persist_dive_to_vault(
            session_factory,
            user_id=user_uuid,
            telegram_id=telegram_id,
            plan=plan,
            dive=result,
            blocked_categories=fired_categories,
        )

    await record_call(
        session_factory, user_id=user_uuid, telegram_id=telegram_id,
        action="dive", url=url, is_onion_url=is_onion,
        duration_s=float(result.duration_s or 0),
        blocked_categories=fired_categories, status="success",
    )

    title = _html_escape(result.title or "(без названия)")
    head = (
        f"📄 <b>{title}</b>\n"
        f"<code>{_html_escape(result.url)}</code>\n"
        f"⏱ {result.duration_s}s · {result.size_bytes} байт"
    )
    if fired_categories:
        head += (
            f"\n🛡 <i>контент частично редактирован: "
            f"{', '.join(fired_categories)}</i>"
        )
    if note_slug:
        head += (
            f"\n💾 <i>сохранено в vault: <code>wiki-sources/"
            f"{_html_escape(note_slug)}</code></i>"
        )

    await message.answer(
        head, parse_mode="HTML", disable_web_page_preview=True,
    )

    analysis = result.analysis.strip() if result.analysis else ""
    if analysis:
        await _send_html_chunked(
            message,
            "<b>🧠 Анализ (kus-reasoning):</b>\n",
            _html_escape(analysis),
        )

    snippet = scrubbed_content[:3500].strip()
    if snippet:
        await _send_html_chunked(
            message,
            "<b>📋 Превью:</b>\n",
            "<pre>" + _html_escape(snippet) + "</pre>",
            wrap_in_pre=False,
        )


async def _do_map(
    message: Message,
    url: str,
    depth: int,
    session_factory: Any,
    telegram_id: int,
) -> None:
    """Run /map against kyc-onion and post a tree summary.

    The kyc-onion shim returns ``{tree: {parent_url: [child, ...]}, stats}``.
    We render up to ~30 lines (Telegram message limit ≈ 4 kB) showing
    the parent → children adjacency, plus the stats footer.

    Writes one audit row regardless of outcome.
    """
    is_onion = _is_onion_url(url)
    user_uuid = await _resolve_user_uuid(session_factory, telegram_id)
    client = OnionKycClient()
    try:
        result = await client.map(url, depth=depth, max_urls=100)
    except OnionKycUnavailable as exc:
        await record_call(
            session_factory, user_id=user_uuid, telegram_id=telegram_id,
            action="map", url=url, is_onion_url=is_onion,
            status="error", error=type(exc).__name__,
        )
        await message.answer(
            f"🛡 kyc-onion недоступен: <code>{_html_escape(str(exc))[:200]}</code>",
            parse_mode="HTML",
        )
        return
    except OnionKycTimeout:
        await record_call(
            session_factory, user_id=user_uuid, telegram_id=telegram_id,
            action="map", url=url, is_onion_url=is_onion, status="timeout",
        )
        await message.answer(
            "⏱ Crawl не завершился за 10 минут — пропустил."
        )
        return
    except OnionKycError as exc:
        await record_call(
            session_factory, user_id=user_uuid, telegram_id=telegram_id,
            action="map", url=url, is_onion_url=is_onion,
            status="error", error=type(exc).__name__,
        )
        await message.answer(
            f"⚠️ Ошибка crawl: <code>{_html_escape(str(exc))[:300]}</code>",
            parse_mode="HTML",
        )
        return

    pages = int(result.stats.get("pages_crawled", 0) or 0)
    duration = float(result.stats.get("duration_s", 0) or 0)
    await record_call(
        session_factory, user_id=user_uuid, telegram_id=telegram_id,
        action="map", url=url, is_onion_url=is_onion,
        pages_crawled=pages, duration_s=duration, status="success",
    )

    await message.answer(
        _format_map_result(result),
        parse_mode="HTML",
        disable_web_page_preview=True,
    )


def _format_map_result(result: MapResult) -> str:
    """Render the BFS tree as a compact Telegram-safe HTML message.

    We list up to 30 unique URLs, grouped by parent. Truncates URLs
    to 80 chars so the message stays under the 4096-byte Telegram cap.
    """
    parts = [
        f"🗺 <b>onionKyc map</b>",
        f"<code>{_html_escape(result.url)}</code>\n",
    ]
    stats = result.stats or {}
    pages_crawled = stats.get("pages_crawled", 0)
    duration = stats.get("duration_s", 0)
    parts.append(
        f"<i>страниц: {pages_crawled} · "
        f"depth={stats.get('depth', '?')} · "
        f"{duration}s</i>\n"
    )

    tree = result.tree or {}
    if not tree:
        parts.append("(пустое дерево — сайт не отдал ссылки)")
        return "\n".join(parts)

    shown = 0
    cap = 30
    for parent, children in list(tree.items())[:cap]:
        if shown >= cap:
            break
        parent_short = _html_escape(str(parent))[:80]
        parts.append(f"\n🔗 <b>{parent_short}</b>")
        for child in (children or [])[: cap - shown]:
            child_short = _html_escape(str(child))[:80]
            parts.append(f"  └ <code>{child_short}</code>")
            shown += 1
            if shown >= cap:
                break

    total_children = sum(len(v or []) for v in tree.values())
    if total_children > cap:
        parts.append(
            f"\n<i>… показано {cap} из {total_children} ссылок. "
            "Полная карта в логах админа.</i>"
        )
    return "\n".join(parts)


__all__ = ["create_onion_router"]
