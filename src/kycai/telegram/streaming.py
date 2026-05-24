"""Streaming reply helpers for Telegram.

Two entry points:

- :func:`stream_reply` — OpenClaw-style ``partial`` streaming for plain
  text generations (``/code``). Single preview message, edited in place.
- :func:`stream_reasoning_reply` — OpenClaw-style ``/reasoning stream``:
  thinking deltas drive a live preview bubble, answer deltas accumulate
  into a new message sent after reasoning finishes.
"""

from __future__ import annotations

import asyncio
import html as _html
from collections.abc import AsyncGenerator
from contextlib import suppress
from typing import Any

import structlog
from aiogram.enums import ChatAction
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import Message

from kycai.telegram.md_html import markdown_to_telegram_html

log = structlog.get_logger(__name__)

_PLACEHOLDER = "⏳ Генерирую..."
# Telegram BadRequest substrings that mean "target message is gone"
# (vs. "HTML parse failed"). When we see one of these we stop editing
# altogether instead of hammering with a plain-text fallback.
_GONE_MARKERS = ("message to edit not found", "message can't be edited", "chat not found")


def _is_gone(exc: TelegramBadRequest) -> bool:
    msg = str(exc).lower()
    return any(m in msg for m in _GONE_MARKERS)


async def _safe_edit_html(
    msg: Any,
    html_text: str,
    plain_fallback: str,
) -> bool:
    """Edit *msg* preferring HTML, falling back to plain text.

    Returns ``True`` if the message is still editable, ``False`` when
    Telegram reports the target is gone — callers can drop their
    reference to avoid further attempts. All other exceptions are
    swallowed with a ``debug`` log so the streaming loop never breaks.
    """
    try:
        await msg.edit_text(html_text, parse_mode="HTML")
        return True
    except TelegramBadRequest as html_exc:
        if _is_gone(html_exc):
            return False
        try:
            await msg.edit_text(plain_fallback, parse_mode=None)
            return True
        except TelegramBadRequest as plain_exc:
            if _is_gone(plain_exc):
                return False
            log.debug("telegram.edit.dropped", html=str(html_exc), plain=str(plain_exc))
            return True
        except Exception as plain_exc:  # noqa: BLE001
            log.debug("telegram.edit.failed", error=str(plain_exc))
            return True
    except Exception as html_exc:  # noqa: BLE001
        log.debug("telegram.edit.failed", error=str(html_exc))
        return True
_THINKING_PLACEHOLDER = "🧠 Думаю..."
_THINKING_HEADER = "🧠 <b>Reasoning</b>\n<blockquote expandable>"
_THINKING_FOOTER = "</blockquote>"
_TYPING_INTERVAL: float = 4.0

# Progress phase → UI status marker (typewriter header). Kept short so
# the header doesn't push the streamed content off-screen on mobile.
_PROGRESS_LABELS: dict[str, str] = {
    "analyzing": "🧠 Анализирую…",
    "searching": "🔍 Ищу в интернете…",
    "fetching": "📄 Читаю источник…",
    "weather": "🌤 Погода…",
    "synthesizing": "✍️ Формирую ответ…",
    # Coder-sandbox phases (see kycai.agents.coder_loop)
    "plan": "🧠 Планирую…",
    "write": "📝 Пишу код…",
    "exec": "🏃 Запускаю в песочнице…",
    "debug": "🐛 Отлаживаю…",
    "install": "📦 Устанавливаю пакеты…",
    # 2026-04-26 — periodic heartbeat from agent_loop while a slow
    # ``micro_run`` / ``sandbox_exec`` is in flight. Re-fired every
    # 5 seconds so ``on_progress`` re-pings Telegram's typing
    # indicator and the user knows the bot is alive.
    "running": "🏃 Выполняется в песочнице…",
    "done": "",
}


async def stream_reply(
    message: Message,
    stream_gen: AsyncGenerator[str, None],
    *,
    edit_interval: float = 1.5,
    chunk_limit: int = 4_000,
) -> str:
    """Consume *stream_gen* and progressively edit a Telegram reply.

    Parameters
    ----------
    message:
        The incoming user message (used to send replies).
    stream_gen:
        Async generator yielding text chunks.
    edit_interval:
        Minimum seconds between message edits (avoids flood limits).
    chunk_limit:
        Max characters per Telegram message. On overflow, a new message
        is started.

    Returns
    -------
    The complete concatenated text of all chunks.
    """
    # Send placeholder immediately so the user sees activity.
    current_msg = await message.answer(_PLACEHOLDER)

    current_text = ""  # text for the current (actively-edited) message
    full_text = ""  # everything generated so far
    last_edit = asyncio.get_event_loop().time()
    last_typing = asyncio.get_event_loop().time()

    async def _safe_edit(msg: Any, text: str) -> None:
        body = text or "…"
        rendered = markdown_to_telegram_html(body) if text else "…"
        await _safe_edit_html(msg, rendered, body)

    async def _safe_typing() -> None:
        with suppress(Exception):
            await message.bot.send_chat_action(  # type: ignore[union-attr]
                message.chat.id, ChatAction.TYPING
            )

    async for chunk in stream_gen:
        full_text += chunk
        now = asyncio.get_event_loop().time()

        # Send typing indicator every _TYPING_INTERVAL seconds.
        if now - last_typing >= _TYPING_INTERVAL:
            await _safe_typing()
            last_typing = now

        # Check if adding this chunk would overflow the current message.
        if len(current_text) + len(chunk) > chunk_limit:
            # Phase 24 — split the accumulated buffer at a logical
            # boundary instead of chopping mid-word. The first
            # piece finalises the current bubble; the remainder
            # (plus the new chunk) starts the overflow bubble.
            from kycai.telegram.text_format import smart_split

            combined = current_text + chunk
            parts = smart_split(combined, chunk_limit)
            await _safe_edit(current_msg, parts[0])
            current_msg = await message.answer("…")
            # Concatenate any tail parts back into the running buffer
            # so the next iteration keeps streaming into the new bubble.
            current_text = "".join(parts[1:])
            last_edit = asyncio.get_event_loop().time()
        else:
            current_text += chunk

        # Periodic edit of the current message.
        if now - last_edit >= edit_interval:
            await _safe_edit(current_msg, current_text)
            last_edit = now

    # Final edit to show the complete text for the current message.
    await _safe_edit(current_msg, current_text)

    return full_text


async def stream_reasoning_reply(
    message: Message,
    reasoning_gen: AsyncGenerator[tuple[str, str], None],
    *,
    edit_interval: float = 1.5,
    chunk_limit: int = 4_000,
    thinking_preview_limit: int = 3_500,
) -> tuple[str, str]:
    """OpenClaw-style `/reasoning stream` for Telegram.

    Drives a two-region UI from the ``(kind, delta)`` stream emitted by
    :func:`kycai.llm.lite_client.handle_reasoning_streaming`:

    * **Thinking deltas** update a single live preview bubble (edited
      in place every ``edit_interval`` seconds). The bubble is wrapped
      in a Telegram expandable ``<blockquote expandable>`` so long CoT
      doesn't overwhelm the chat. If the running thinking text exceeds
      ``thinking_preview_limit`` chars, the tail is kept and the head
      is replaced with ``…`` ellipsis to avoid editMessageText rejects.
    * **Answer deltas** accumulate in a buffer and are sent as a fresh
      message (or chain of messages for overflow) only after the stream
      finishes — OpenClaw docs: "final answer is sent without reasoning
      text".

    Returns ``(thinking_full, answer_full)``.
    """
    preview = await message.answer(_THINKING_PLACEHOLDER)
    thinking = ""
    answer = ""
    last_edit = asyncio.get_event_loop().time()
    last_typing = asyncio.get_event_loop().time()

    async def _safe_edit(msg: Any, html_text: str) -> None:
        # Reasoning preview — ``html_text`` is already pre-rendered
        # (header + escaped body + footer). Plain fallback strips the
        # blockquote wrappers so a TelegramBadRequest on the HTML still
        # leaves the user with readable text.
        plain = html_text.replace(_THINKING_HEADER, "🧠 Reasoning\n").replace(_THINKING_FOOTER, "")
        await _safe_edit_html(msg, html_text, plain)

    async def _safe_typing() -> None:
        with suppress(Exception):
            await message.bot.send_chat_action(  # type: ignore[union-attr]
                message.chat.id, ChatAction.TYPING
            )

    def _render_preview(text: str) -> str:
        body = text
        if len(body) > thinking_preview_limit:
            body = "…" + body[-thinking_preview_limit:]
        # Escape the raw thinking body so stray `<` doesn't break the
        # HTML parse on the expandable blockquote wrapper.
        return f"{_THINKING_HEADER}{_html.escape(body)}{_THINKING_FOOTER}"

    async for kind, delta in reasoning_gen:
        now = asyncio.get_event_loop().time()
        if now - last_typing >= _TYPING_INTERVAL:
            await _safe_typing()
            last_typing = now

        if kind == "thinking":
            thinking += delta
            if now - last_edit >= edit_interval:
                await _safe_edit(preview, _render_preview(thinking))
                last_edit = now
        elif kind == "answer":
            answer += delta

    # Final preview edit (if any thinking happened).
    if thinking:
        await _safe_edit(preview, _render_preview(thinking))

    # Answer sent as a separate fresh message, chunked on paragraph
    # boundaries when larger than chunk_limit. Render each chunk via
    # the MD→HTML converter, with a plain-text fallback when Telegram
    # rejects the HTML (malformed tag, stray <, etc.).
    if answer.strip():
        from kycai.telegram.ai_commands import _chunks
        from kycai.telegram.md_html import safe_send_html

        for part in _chunks(answer, size=chunk_limit):
            if not part.strip():
                continue
            await safe_send_html(message.answer, part)

    return thinking, answer


class StreamingEditor:
    """Typewriter-style progressive message editor for the tooled agent loop.

    Lifecycle:

    1. ``await start()`` — send a placeholder message.
    2. ``await on_progress(phase)`` — swap the status header. Called
       from the agent loop's ``progress_cb``.
    3. ``await on_delta(text)`` — append streamed text to the active
       message, rate-limited to ``edit_interval`` to stay under
       Telegram's edit-rate limit. When the message grows past
       ``chunk_limit`` a fresh continuation message is started.
    4. ``await finalize(text)`` — flush any buffered edit and, on
       overflow, make sure the final message matches ``text``.

    The class is callable: ``editor("phase")`` and ``editor(text)``
    both dispatch to the right hook based on which keys are in
    ``_PROGRESS_LABELS``. This is how we can pass the same object as
    both ``progress_cb`` and ``delta_cb`` without making handlers
    juggle two references.
    """

    def __init__(
        self,
        message: Message,
        *,
        edit_interval: float = 1.2,
        chunk_limit: int = 4_000,
    ) -> None:
        self._message = message
        self._edit_interval = edit_interval
        self._chunk_limit = chunk_limit
        self._current_msg: Any = None
        self._current_text = ""
        self._full_text = ""
        self._phase = "analyzing"
        self._last_edit = 0.0
        self._last_typing = 0.0
        self._started = False

    @property
    def full_text(self) -> str:
        return self._full_text

    async def start(self) -> None:
        if self._started:
            return
        self._started = True
        header = _PROGRESS_LABELS.get(self._phase, "")
        placeholder = header or _PLACEHOLDER
        self._current_msg = await self._message.answer(placeholder)
        self._last_edit = asyncio.get_event_loop().time()
        self._last_typing = self._last_edit

    async def on_progress(self, phase: str) -> None:
        """Set the current phase; updates the header on the next edit."""
        # 2026-04-26 — ``tool_boundary`` reset. Fired by agent_loop
        # AFTER a tool result has been processed so the next chunk of
        # assistant content replaces the previous intermediate
        # message instead of stacking up below it. Without this, a
        # tool-heavy turn produces 5–8 separate Telegram bubbles
        # («сначала скачаю…», «теперь запишу…», «хм, ошибка…»,
        # …) which scroll past the user. With this, all those status
        # blurbs land in ONE bubble, replacing each other on every
        # tool boundary.
        if phase == "tool_boundary":
            self._current_text = ""
            self._full_text = ""
            if self._current_msg is not None:
                await self._edit_current("", force=True)
            return
        self._phase = phase
        if phase == "done":
            return
        # Force a header-only edit immediately while no content is yet
        # streamed so the user sees "searching…" etc. promptly.
        if not self._full_text and self._current_msg is not None:
            await self._flush(force=True)
        # 2026-04-26 — ``running`` heartbeat ping. Sent every 5 sec by
        # agent_loop while a slow micro_run / sandbox_exec is in
        # flight. Always fire a typing indicator so the user sees
        # the bot is alive even when there's already streamed
        # content above (so the no-content guard wouldn't flush).
        elif phase == "running" and self._current_msg is not None:
            with suppress(Exception):
                await self._message.bot.send_chat_action(  # type: ignore[union-attr]
                    self._message.chat.id, ChatAction.TYPING
                )

    async def on_delta(self, text: str) -> None:
        """Append *text* and (rate-limited) edit the active message."""
        if not text:
            return
        # First delta ends the header-only state — the status marker
        # disappears and the typewriter content takes over.
        self._full_text += text
        if len(self._current_text) + len(text) > self._chunk_limit:
            # Finalise the current (full) message at its limit, then
            # open a continuation for overflow. The header is dropped
            # on continuations — it'd otherwise appear twice.
            await self._edit_current(self._current_text, force=True)
            self._current_msg = await self._message.answer("…")
            self._current_text = text[: self._chunk_limit]
            self._last_edit = asyncio.get_event_loop().time()
            return
        self._current_text += text
        await self._flush(force=False)

    async def finalize(self, final_text: str | None = None) -> str:
        """Ensure the active message shows the full current segment.

        *final_text* is an optional override (full agent reply). When
        present it's used only to reconcile drift if the streamed
        deltas differ from what the agent loop returned (e.g. L4
        Sources auto-inject). The return value is the authoritative
        full answer text for the caller to log/persist.
        """
        if self._current_msg is None:
            return self._full_text
        if final_text is not None and final_text != self._full_text:
            # The agent loop post-processed the text (e.g. appended a
            # Sources block). Swap the active segment to the tail of
            # the final text so the user sees the enriched output.
            # For simplicity: if the final text fits the current msg,
            # overwrite in place; otherwise append the diff as a new
            # message and leave the streamed one as-is.
            if len(final_text) <= self._chunk_limit:
                await self._edit_current(final_text, force=True, raw=True)
                self._full_text = final_text
                return final_text
            extra = final_text[len(self._full_text) :]
            await self._edit_current(self._current_text, force=True)
            if extra.strip():
                for part in _chunks_simple(extra, self._chunk_limit):
                    with suppress(Exception):
                        await self._message.answer(part)
            self._full_text = final_text
            return final_text
        await self._edit_current(self._current_text, force=True)
        return self._full_text

    async def _flush(self, *, force: bool) -> None:
        loop = asyncio.get_event_loop()
        now = loop.time()
        if now - self._last_typing >= _TYPING_INTERVAL:
            with suppress(Exception):
                await self._message.bot.send_chat_action(  # type: ignore[union-attr]
                    self._message.chat.id, ChatAction.TYPING
                )
            self._last_typing = now
        if not force and (now - self._last_edit < self._edit_interval):
            return
        await self._edit_current(self._current_text, force=True)

    async def _edit_current(
        self, body: str, *, force: bool, raw: bool = False
    ) -> None:
        if self._current_msg is None:
            return
        header = "" if raw else _PROGRESS_LABELS.get(self._phase, "")
        # Render the Markdown body to Telegram HTML; header is literal
        # text we control so it's escaped and concatenated as-is.
        body_html = markdown_to_telegram_html(body) if body else ""
        header_html = _html.escape(header) if header else ""
        if header_html and body_html:
            rendered_html = f"{header_html}\n\n{body_html}"
        else:
            rendered_html = body_html or header_html or "…"
        plain_fallback = (
            f"{header}\n\n{body}".strip() if header and body else (body or header or "…")
        )
        # ``_safe_edit_html`` returns False when Telegram reports the
        # target message is gone — clear our reference so subsequent
        # edits don't keep hammering a dead id.
        alive = await _safe_edit_html(
            self._current_msg, rendered_html, plain_fallback
        )
        if not alive:
            self._current_msg = None
        self._last_edit = asyncio.get_event_loop().time()

    # Convenience: call-site can just do ``await editor(frame)``.
    async def __call__(self, frame: str) -> None:
        if frame in _PROGRESS_LABELS:
            await self.on_progress(frame)
        else:
            await self.on_delta(frame)


def _chunks_simple(text: str, size: int) -> list[str]:
    return [text[i : i + size] for i in range(0, len(text), size)] or [""]
