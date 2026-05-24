"""Explicit LLM commands: /ask (auto), /code (coder), /think (reasoning with CoT).

Every request is attributed to the calling Telegram user via a LiteLLM virtual
key (provisioned in Phase 5.1 Gate 1). If the user predates provisioning or
provisioning failed, we fall back to master key — the call still succeeds
but SpendLogs won't break down per-user. ``user="tg:<tid>"`` is always set so
dashboards can count distinct users regardless of key path.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Any
from collections.abc import Iterator

import structlog
from aiogram import Router
from aiogram.enums import ChatAction
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.types import Message, ReactionTypeEmoji

from kycai.agents.agent_loop import handle_tooled_conversation
from kycai.agents.router_heuristic import assess_search_need
from kycai.chat.history import append_message, load_history, trim_history
from kycai.config.plans import get_plan
from kycai.llm.lite_client import (
    BudgetExceededError,
    handle_reasoning_streaming,
    handle_streaming,
)
from kycai.llm.tenancy import get_user_key
from kycai.profile.service import get_or_create_user
from kycai.telegram.streaming import (
    StreamingEditor,
    stream_reasoning_reply,
    stream_reply,
)
from kycai.tools.file_delivery import drain_files
from aiogram.types import BufferedInputFile
from kycai.config.settings import get_settings

log = structlog.get_logger(__name__)

_TG_MAX: int = 4000  # Telegram hard limit 4096; leave margin for markup


def _chunks(text: str, size: int = _TG_MAX) -> Iterator[str]:
    """Split long text into Telegram-sized chunks at logical
    boundaries (paragraph → heading / list-item start → line →
    sentence → word). Telegram-aware: never splits inside an HTML
    tag or a ``<pre>`` block."""
    from kycai.telegram.text_format import smart_split

    for part in smart_split(text, size):
        yield part


def _typing_loop(bot_send, chat_id: int, stop: asyncio.Event) -> asyncio.Task:
    """Keep 'typing...' action alive while the model thinks."""

    async def _loop() -> None:
        while not stop.is_set():
            with suppress(Exception):
                await bot_send(chat_id, ChatAction.TYPING)
            try:
                await asyncio.wait_for(stop.wait(), timeout=4.0)
            except TimeoutError:
                continue

    return asyncio.create_task(_loop())


async def _send_chunked(message: Message, text: str, *, parse_mode: str | None = None) -> None:
    for part in _chunks(text):
        if not part.strip():
            continue
        await _safe_answer(message, part, parse_mode=parse_mode)


async def _flush_pending_files(message: Message, redis: Any, user_tag: str) -> int:
    """Drain the file-build queue for *user_tag* and ship each entry as
    a Telegram document. Returns the count delivered.

    Called from every entry point that runs ``handle_tooled_conversation``
    so that ``build_file`` tool invocations actually reach the user.
    Errors here are logged and swallowed — the LLM's text reply is the
    primary message and we never want a failed document send to also
    suppress that.
    """
    if redis is None:
        return 0
    pending = await drain_files(redis, user_tag)
    sent = 0
    # Mime types where the payload bytes ARE the source text — caching
    # them lets a reply-to-document follow-up like "переделай в pdf"
    # resolve back to the original content. Binary formats (docx /
    # pdf / xlsx) skip this — we don't have the LLM's original text
    # input on this code path.
    _TEXT_MIMES = {
        "text/plain", "text/markdown", "text/html",
        "text/csv", "application/json", "application/xml",
    }
    tid_int: int | None = None
    if user_tag.startswith("tg:"):
        try:
            tid_int = int(user_tag[3:])
        except ValueError:
            tid_int = None
    for entry in pending:
        try:
            sent_msg = await message.answer_document(
                BufferedInputFile(entry["payload"], filename=entry["filename"]),
                caption=entry.get("caption") or None,
            )
            sent += 1
            mime = (entry.get("mime") or "").lower()
            if (
                tid_int is not None
                and sent_msg is not None
                and (mime in _TEXT_MIMES or mime.startswith("text/"))
            ):
                from kycai.telegram.reply_cache import (
                    cache_assistant_message,
                )

                try:
                    body_text = entry["payload"].decode("utf-8", errors="replace")
                except Exception:
                    body_text = ""
                if body_text:
                    await cache_assistant_message(
                        redis, tid_int, sent_msg.message_id, body_text
                    )
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "ai_commands.flush_pending_files.send_failed",
                user_tag=user_tag,
                filename=entry.get("filename"),
                error=str(exc),
            )
    return sent


async def _resolve_tenancy(tid: int, session_factory: Any) -> tuple[str | None, str]:
    """Return ``(api_key_or_None, user_id_tag)`` for the given telegram id.

    Ensures the ``users`` row exists (may provision a LiteLLM key as a side
    effect) and returns the decrypted virtual key if available. ``user_id_tag``
    is always ``"tg:<tid>"`` for SpendLogs attribution even if we had to
    fall back to master key.
    """
    try:
        async with session_factory() as session:
            user = await get_or_create_user(session, tid)
            api_key = await get_user_key(user)
        return api_key, f"tg:{tid}"
    except Exception as exc:
        log.warning("tenancy_resolve_failed", tid=tid, error=str(exc))
        return None, f"tg:{tid}"


_BUDGET_MESSAGE = (
    "⏱️ Вы достигли лимита по токенам / запросам на сегодня.\n"
    "Лимит сбрасывается в 00:00 UTC. До тех пор команды /ask /code /think "
    "будут возвращать эту ошибку."
)

# OpenClaw `ackReaction: "👀"` — emoji reaction sent on the user's
# message as soon as the handler accepts it. Gives immediate feedback
# that the bot is working before the first send/edit lands.
_ACK_EMOJI = "👀"


async def _persist_turn(
    redis: Any,
    tid: int,
    plan: str,
    user_text: str,
    assistant_text: str,
    session_factory: Any = None,
) -> None:
    """Append a (user, assistant) pair to the shared chat history.

    Cross-model context sharing — every /code, /think, /ask turn lands
    in the same Redis key as default text turns (``chat:history:{tid}``)
    so the coder's output is visible to a reasoning explanation request,
    and vice-versa.

    Phase 16: when *session_factory* is supplied, every turn is also
    persisted to the user's active chat row in ``chat_messages`` so
    the recall tool can search it. ``append_message`` resolves the
    active chat itself.
    """
    if not user_text or not assistant_text:
        return
    try:
        max_hist = int(
            get_plan(plan).get("max_history_messages", 20) or 20
        )
        await append_message(
            redis, tid, "user", user_text,
            session_factory=session_factory, plan=plan,
        )
        await append_message(
            redis, tid, "assistant", assistant_text,
            session_factory=session_factory, plan=plan,
        )
        await trim_history(redis, tid, max_hist)
    except Exception as exc:  # noqa: BLE001
        log.debug("persist_turn_failed", tid=tid, error=str(exc))

    from kycai.chats.llm_helpers import maybe_auto_title_active

    await maybe_auto_title_active(
        tid=tid, plan=plan, session_factory=session_factory,
    )


async def _load_chat_history(redis: Any, tid: int, plan: str) -> list[dict[str, Any]]:
    """Return the last ``max_history_messages`` entries for *tid*."""
    try:
        max_hist = int(
            get_plan(plan).get("max_history_messages", 20) or 20
        )
        history = await load_history(redis, tid)
        return history[-max_hist:] if max_hist > 0 else history
    except Exception as exc:  # noqa: BLE001
        log.debug("load_history_failed", tid=tid, error=str(exc))
        return []


async def _ack_reaction(message: Message) -> None:
    """Best-effort 👀 reaction on the incoming user message.

    Swallows all failures — reactions require Bot API 7.0+ and some
    chat types or admin configs disallow them. Not critical UX.
    """
    with suppress(Exception):
        bot = message.bot
        if bot is None:
            return
        await bot.set_message_reaction(
            chat_id=message.chat.id,
            message_id=message.message_id,
            reaction=[ReactionTypeEmoji(emoji=_ACK_EMOJI)],
        )


async def _safe_answer(
    message: Message, text: str, *, parse_mode: str | None = "HTML"
) -> None:
    """Send *text* preferring ``parse_mode``; retry as plain text on
    :class:`TelegramBadRequest` parsing errors.

    Matches OpenClaw's "if parsing fails, retry as plain text"
    behaviour (docs.openclaw.ai/channels/telegram). Without this, a
    single stray ``<`` inside model output can swallow the entire
    reply.
    """
    try:
        await message.answer(text, parse_mode=parse_mode)
    except TelegramBadRequest as exc:
        log.info(
            "telegram.parse_fallback_plaintext",
            parse_mode=parse_mode,
            error=str(exc),
        )
        with suppress(Exception):
            await message.answer(text, parse_mode=None)
    except Exception as exc:
        log.warning("telegram.answer_failed", error=str(exc))

# OpenClaw `progress` preview — status markers edited in place on a
# single preview message while the agent loop runs. Mirrors the way
# ChatGPT / Claude.ai surface "Searching the web..." / "Reading page..."
# affordances so the user sees motion during the 5-15 s tool flow.
_PROGRESS_TEXT: dict[str, str] = {
    "analyzing": "🧠 Анализирую запрос...",
    "searching": "🔍 Ищу в интернете...",
    "fetching": "📥 Читаю страницу...",
    "weather": "🌡️ Проверяю погоду...",
    "synthesizing": "✍️ Составляю ответ...",
    "done": "✅ Готово",
}


class _ProgressPreview:
    """Single-message live progress preview bound to an incoming
    Telegram message.

    ``cb(phase)`` edits the preview with the localized status text.
    Deduplicates same-phase re-fires and swallows all Telegram errors
    (floodwait, message-not-modified) so the agent loop is never
    interrupted by a cosmetic failure.
    """

    def __init__(self, message: Message) -> None:
        self._message = message
        self._sent: Any = None
        self._last_phase: str | None = None

    async def start(self) -> None:
        with suppress(Exception):
            self._sent = await self._message.answer(_PROGRESS_TEXT["analyzing"])

    async def __call__(self, phase: str) -> None:
        if self._sent is None or phase == self._last_phase:
            return
        text = _PROGRESS_TEXT.get(phase)
        if not text:
            return
        self._last_phase = phase
        with suppress(Exception):
            await self._sent.edit_text(text)

    async def finalize(self, text: str, *, parse_mode: str | None = None) -> None:
        """Replace preview content with the final answer (first chunk).

        Overflow chunks are sent as fresh messages by the caller via
        :func:`_send_chunked`. Passing an empty ``text`` keeps the
        last status marker visible (caller should handle the empty
        case with its own error notice).
        """
        if not text:
            return
        first, _, rest = text.partition("\n\n")
        head = text if len(text) <= _TG_MAX else (first if len(first) <= _TG_MAX else text[:_TG_MAX])
        tail = text[len(head) :].lstrip() if head != text else ""
        if self._sent is not None:
            with suppress(Exception):
                await self._sent.edit_text(head, parse_mode=parse_mode)
        else:
            with suppress(Exception):
                await self._message.answer(head, parse_mode=parse_mode)
        if tail:
            for part in _chunks(tail, _TG_MAX):
                if not part.strip():
                    continue
                with suppress(Exception):
                    await self._message.answer(part, parse_mode=parse_mode)


async def run_coder_pipeline(
    message: Message,
    prompt: str,
    session_factory: Any,
    redis: Any,
) -> None:
    """Run the full /code agentic pipeline against ``prompt``.

    Extracted from :func:`cmd_code` so the plain-text fallback router
    can auto-route coder-intent messages here without duplicating
    the sandbox-gate / streaming-fallback / answer-delivery scaffolding.
    """
    if not prompt.strip():
        return

    tid = message.from_user.id  # type: ignore[union-attr]
    await _ack_reaction(message)
    api_key, user_tag = await _resolve_tenancy(tid, session_factory)

    from kycai.telegram.coder_reply import (
        is_pure_file_request,
        redeliver_from_cache,
    )

    if is_pure_file_request(prompt):
        done = await redeliver_from_cache(
            message=message,
            redis=redis,
            tid=tid,
            user_prompt=prompt,
            chunk_limit=_TG_MAX,
        )
        if done:
            return

    from kycai.config.plans import has_sandbox
    from kycai.db.queries import get_user_plan

    async with session_factory() as _plan_session:
        user_plan = await get_user_plan(_plan_session, redis, tid)
    sandbox_kill_switch = not get_settings().sandbox_enabled
    if sandbox_kill_switch or not has_sandbox(user_plan):
        try:
            answer = await stream_reply(
                message,
                handle_streaming(
                    prompt,
                    role="coder",
                    api_key=api_key,
                    user_id=user_tag,
                ),
                chunk_limit=_TG_MAX,
            )
        except BudgetExceededError as exc:
            log.info("code_budget_exceeded", tid=tid, error=str(exc))
            await message.answer(_BUDGET_MESSAGE)
            return
        except Exception as exc:
            log.warning("code_failed", tid=tid, error=str(exc))
            await message.answer("⚠️ Ошибка Coder-модели.")
            return
        if not answer.strip():
            await message.answer("⚠️ Coder вернул пустой ответ.")
            await _flush_pending_files(message, redis, user_tag)
            return
        await _persist_turn(redis, tid, user_plan, prompt, answer, session_factory)
        await _flush_pending_files(message, redis, user_tag)
        return

    editor = StreamingEditor(message, chunk_limit=_TG_MAX)
    await editor.start()
    await editor.on_progress("plan")

    from kycai.agents.coder_loop import handle_coder_session

    history = await _load_chat_history(redis, tid, user_plan)

    # 2026-04-26 — planner pre-pass for coder turns. Decompose the
    # user's coding ask into a short numbered plan via the planner
    # subagent BEFORE the coder writes a single line. The plan is
    # injected into the user message as a directive block; the coder
    # follows it as a recipe instead of free-running. Skipped on
    # short trivial asks (<8 words) where decomposition is overkill,
    # or on bare follow-ups that obviously continue a prior turn.
    enriched_prompt = prompt
    if len(prompt.split()) >= 8:
        try:
            from kycai.agents.subagent import run_subagent
            from kycai.agents import subagents as _sa  # noqa: F401
            plan_result = await run_subagent(
                subagent_type="planner",
                task=prompt,
                api_key=api_key,
            )
            if plan_result.success and (plan_result.output or "").strip():
                enriched_prompt = (
                    "──── ПЛАН (от planner-субагента) ────\n"
                    + plan_result.output.strip()
                    + "\n──── END ────\n"
                    + "Следуй этому плану шаг за шагом: каждый "
                    + "пункт — отдельный sandbox_write_file + "
                    + "sandbox_exec при необходимости. После "
                    + "финального успешного запуска выдай intro + "
                    + "code-block + outro как обычно.\n\n"
                    + "Исходный запрос пользователя:\n"
                    + prompt
                )
                log.info(
                    "code_planner_pre_pass_applied",
                    tid=tid,
                    plan_chars=len(plan_result.output),
                )
        except Exception as exc:  # noqa: BLE001 — non-fatal
            log.warning(
                "code_planner_pre_pass_failed",
                tid=tid,
                error=str(exc),
            )

    try:
        answer = await handle_coder_session(
            user_id=user_tag,
            user_message=enriched_prompt,
            tid=tid,
            redis=redis,
            plan=user_plan,
            api_key=api_key,
            history=history,
            delta_cb=None,
            progress_cb=editor.on_progress,
        )
    except BudgetExceededError as exc:
        log.info("code_budget_exceeded", tid=tid, error=str(exc))
        await message.answer(_BUDGET_MESSAGE)
        return
    except Exception as exc:
        log.warning("code_failed", tid=tid, error=str(exc))
        await message.answer("⚠️ Ошибка Coder-агента.")
        return

    if not answer.strip():
        await message.answer("⚠️ Coder вернул пустой ответ.")
        return

    from kycai.telegram.coder_reply import deliver_coder_reply

    await deliver_coder_reply(
        editor=editor,
        answer=answer,
        chunk_limit=_TG_MAX,
        user_prompt=prompt,
        redis=redis,
        tid=tid,
    )

    await _persist_turn(redis, tid, user_plan, prompt, answer, session_factory)
    await _flush_pending_files(message, redis, user_tag)


def create_ai_commands_router() -> Router:
    """Router for /ask, /code, /think — explicit LLM invocations."""
    router = Router(name="ai_commands")

    @router.message(Command("ask"))
    async def cmd_ask(
        message: Message,
        command: CommandObject,
        session_factory: Any,
        redis: Any,
    ) -> None:
        prompt = (command.args or "").strip()
        if not prompt:
            await message.answer(
                "Использование: <code>/ask ваш вопрос</code>\n"
                "Модель сама решит, нужен ли web_search. "
                "Для принудительного поиска — <code>/search</code>."
            )
            return

        tid = message.from_user.id  # type: ignore[union-attr]
        await _ack_reaction(message)
        api_key, user_tag = await _resolve_tenancy(tid, session_factory)

        # Repackage shortcut: "/ask отправь предыдущий ответ как docx"
        # → ship cached last assistant turn directly without LLM call.
        # Mirror of the coder_reply pure-file shortcut for /code.
        from kycai.telegram.file_repackage import (
            detect_repackage_intent,
            repackage_last_reply,
        )

        repkg_fmt, repkg_name = detect_repackage_intent(prompt)
        if repkg_fmt is not None:
            done = await repackage_last_reply(
                message=message,
                redis=redis,
                tid=tid,
                fmt=repkg_fmt,
                custom_name=repkg_name,
            )
            if done:
                return
            # No cache → fall through to the normal LLM flow.

        # Phase 5.4 — strong_yes signals force tool use on iter 1 even for /ask.
        force = assess_search_need(prompt).signal == "strong_yes"

        # Phase A' — skills hydrate for /ask with the caller's plan so
        # tier-gated skills are scoped correctly. No-op when
        # SKILLS_ENABLED is off or caller isn't admin (admin-only canary).
        from kycai.db.queries import get_user_plan
        from kycai.skills.integration import hydrate_skills

        async with session_factory() as _plan_session:
            plan = await get_user_plan(_plan_session, redis, tid)
        skills_block = hydrate_skills(
            message=prompt,
            plan=plan,
            context="/ask",
            tid=tid,
        )

        editor = StreamingEditor(message)
        await editor.start()
        stop = asyncio.Event()
        typing_task = _typing_loop(message.bot.send_chat_action, message.chat.id, stop)

        history = await _load_chat_history(redis, tid, plan)

        try:
            answer = await handle_tooled_conversation(
                user_tag,
                prompt,
                # /ask is the cheap conversational tier (kus-chat on Alex2 GGUF).
                # Heavy reasoning is /think; coding is /code; auto-routing
                # is the unprefixed plain-text path.
                role="chat",
                history=history,
                redis=redis,
                api_key=api_key,
                extra_system=skills_block,
                force_tool_use=force,
                progress_cb=editor.on_progress,
                delta_cb=editor.on_delta,
                session_factory=session_factory,
                settings=get_settings(),
                plan=plan,
            )
        except BudgetExceededError as exc:
            log.info("ask_budget_exceeded", tid=tid, error=str(exc))
            await message.answer(_BUDGET_MESSAGE)
            return
        except Exception as exc:
            log.warning("ask_failed", tid=tid, error=str(exc))
            await message.answer("⚠️ Ошибка LLM. Попробуйте позже.")
            return
        finally:
            stop.set()
            with suppress(Exception):
                await typing_task

        await _persist_turn(redis, tid, plan, prompt, answer, session_factory)

        if not answer.strip():
            await message.answer("⚠️ Пустой ответ от модели.")
            await _flush_pending_files(message, redis, user_tag)
            return
        # Phase E.15 — cloud UX parity, see handlers.py:326 comment.
        from kycai.telegram.coder_reply import deliver_coder_reply

        await deliver_coder_reply(
            editor=editor,
            answer=answer,
            chunk_limit=_TG_MAX,
            user_prompt=prompt,
            redis=redis,
            tid=tid,
        )
        await _flush_pending_files(message, redis, user_tag)

    @router.message(Command("search"))
    async def cmd_search(
        message: Message,
        command: CommandObject,
        session_factory: Any,
        redis: Any,
    ) -> None:
        """Force web-search mode (tool_choice='required' on iter 1)."""
        prompt = (command.args or "").strip()
        if not prompt:
            await message.answer(
                "Использование: <code>/search что искать в интернете</code>\n"
                "Принудительно вызовет web_search на первой итерации — "
                "используй когда /ask упорно отвечает без поиска."
            )
            return

        tid = message.from_user.id  # type: ignore[union-attr]
        await _ack_reaction(message)
        api_key, user_tag = await _resolve_tenancy(tid, session_factory)

        editor = StreamingEditor(message)
        await editor.start()
        stop = asyncio.Event()
        typing_task = _typing_loop(message.bot.send_chat_action, message.chat.id, stop)

        from kycai.db.queries import get_user_plan as _get_plan_s

        async with session_factory() as _ps_s:
            search_plan = await _get_plan_s(_ps_s, redis, tid)
        history = await _load_chat_history(redis, tid, search_plan)

        try:
            answer = await handle_tooled_conversation(
                user_tag,
                prompt,
                role="reasoning",
                history=history,
                force_tool_use=True,
                redis=redis,
                api_key=api_key,
                progress_cb=editor.on_progress,
                delta_cb=editor.on_delta,
                session_factory=session_factory,
                settings=get_settings(),
                plan=search_plan,
            )
        except BudgetExceededError as exc:
            log.info("search_budget_exceeded", tid=tid, error=str(exc))
            await message.answer(_BUDGET_MESSAGE)
            return
        except Exception as exc:
            log.warning("search_failed", tid=tid, error=str(exc))
            await message.answer("⚠️ Ошибка поиска. Попробуйте позже.")
            return
        finally:
            stop.set()
            with suppress(Exception):
                await typing_task

        await _persist_turn(redis, tid, search_plan, prompt, answer, session_factory)

        if not answer.strip():
            await message.answer("⚠️ Пустой ответ от модели.")
            await _flush_pending_files(message, redis, user_tag)
            return
        # Phase E.15 — cloud UX parity, see handlers.py:326 comment.
        from kycai.telegram.coder_reply import deliver_coder_reply

        await deliver_coder_reply(
            editor=editor,
            answer=answer,
            chunk_limit=_TG_MAX,
            user_prompt=prompt,
            redis=redis,
            tid=tid,
        )
        await _flush_pending_files(message, redis, user_tag)

    @router.message(Command("code"))
    async def cmd_code(
        message: Message,
        command: CommandObject,
        session_factory: Any,
        redis: Any,
    ) -> None:
        prompt = (command.args or "").strip()
        if not prompt:
            await message.answer(
                "Использование: <code>/code задача для кодинга</code>\n"
                "Я напишу код, запущу его в песочнице, отлажу и отвечу "
                "уже рабочим решением."
            )
            return
        await run_coder_pipeline(message, prompt, session_factory, redis)

    @router.message(Command("think"))
    async def cmd_think(
        message: Message,
        command: CommandObject,
        session_factory: Any,
        redis: Any,
    ) -> None:
        prompt = (command.args or "").strip()
        if not prompt:
            await message.answer(
                "Использование: <code>/think сложный вопрос</code>\n"
                "Модель покажет свой reasoning chain и ответ."
            )
            return

        tid = message.from_user.id  # type: ignore[union-attr]
        await _ack_reaction(message)
        api_key, user_tag = await _resolve_tenancy(tid, session_factory)

        from kycai.db.queries import get_user_plan as _get_plan

        async with session_factory() as _ps:
            user_plan = await _get_plan(_ps, redis, tid)
        history = await _load_chat_history(redis, tid, user_plan)

        # OpenClaw `/reasoning stream`: thinking deltas drive a live
        # preview bubble (expandable blockquote); the final answer
        # arrives as a separate message once reasoning finishes.
        try:
            thinking, answer = await stream_reasoning_reply(
                message,
                handle_reasoning_streaming(
                    prompt,
                    history=history,
                    api_key=api_key,
                    user_id=user_tag,
                ),
                chunk_limit=_TG_MAX,
            )
        except BudgetExceededError as exc:
            log.info("think_budget_exceeded", tid=tid, error=str(exc))
            await message.answer(_BUDGET_MESSAGE)
            return
        except Exception as exc:
            log.warning("think_failed", tid=tid, error=str(exc))
            await message.answer("⚠️ Ошибка Reasoning-модели.")
            return

        if not (thinking.strip() or answer.strip()):
            await message.answer("⚠️ Reasoning-модель вернула пустой ответ.")
            return
        await _persist_turn(redis, tid, user_plan, prompt, answer, session_factory)

    return router
