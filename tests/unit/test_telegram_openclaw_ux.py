"""OpenClaw-style Telegram UX tests — progress preview, reasoning stream,
ack reaction, HTML parse fallback.

Each test uses pure-mock aiogram objects; no network or live bot required.
Organized by the commit that introduced the behavior.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram.exceptions import TelegramBadRequest

from kycai.telegram.ai_commands import (
    _ACK_EMOJI,
    _PROGRESS_TEXT,
    _ProgressPreview,
    _ack_reaction,
    _safe_answer,
)
from kycai.telegram.streaming import (
    _THINKING_HEADER,
    stream_reasoning_reply,
)


# ── shared fakes ─────────────────────────────────────────────────────────────


def _make_message(reaction_ok: bool = True) -> tuple[MagicMock, MagicMock]:
    """Return (message_mock, sent_message_mock)."""
    sent = AsyncMock()
    sent.edit_text = AsyncMock()

    msg = AsyncMock()
    msg.answer = AsyncMock(return_value=sent)
    msg.message_id = 42
    msg.chat = MagicMock()
    msg.chat.id = 12345
    msg.from_user = MagicMock()
    msg.from_user.id = 12345
    msg.bot = AsyncMock()
    msg.bot.send_chat_action = AsyncMock()
    if reaction_ok:
        msg.bot.set_message_reaction = AsyncMock()
    else:
        msg.bot.set_message_reaction = AsyncMock(side_effect=RuntimeError("forbidden"))
    return msg, sent


async def _reasoning_gen(*pairs: tuple[str, str]) -> AsyncGenerator[tuple[str, str], None]:
    for pair in pairs:
        yield pair


# ── 👀 ack reaction ──────────────────────────────────────────────────────────


async def test_ack_reaction_fires_on_incoming_message() -> None:
    msg, _ = _make_message()
    await _ack_reaction(msg)

    msg.bot.set_message_reaction.assert_awaited_once()
    call_kwargs = msg.bot.set_message_reaction.await_args.kwargs
    assert call_kwargs["chat_id"] == 12345
    assert call_kwargs["message_id"] == 42
    # Single ReactionTypeEmoji with the 👀 emoji.
    reactions = call_kwargs["reaction"]
    assert len(reactions) == 1
    assert reactions[0].emoji == _ACK_EMOJI


async def test_ack_reaction_swallows_failures() -> None:
    """Older chat types / perms deny reactions — must not bubble."""
    msg, _ = _make_message(reaction_ok=False)
    # Must return without raising even though set_message_reaction raises.
    await _ack_reaction(msg)
    msg.bot.set_message_reaction.assert_awaited_once()


async def test_ack_reaction_noop_when_bot_is_none() -> None:
    msg, _ = _make_message()
    msg.bot = None
    await _ack_reaction(msg)  # no raise


# ── HTML parse fallback ─────────────────────────────────────────────────────


async def test_safe_answer_happy_path_html() -> None:
    msg, _ = _make_message()
    await _safe_answer(msg, "<b>hi</b>", parse_mode="HTML")
    msg.answer.assert_awaited_once_with("<b>hi</b>", parse_mode="HTML")


async def test_safe_answer_retries_as_plaintext_on_parse_error() -> None:
    msg, _ = _make_message()
    msg.answer = AsyncMock(
        side_effect=[
            TelegramBadRequest(method=MagicMock(), message="can't parse entities"),
            AsyncMock(),
        ]
    )
    await _safe_answer(msg, "bad <markup here", parse_mode="HTML")

    assert msg.answer.await_count == 2
    # Second call must use parse_mode=None.
    second_call = msg.answer.await_args_list[1]
    assert second_call.kwargs["parse_mode"] is None


async def test_safe_answer_generic_failure_swallowed() -> None:
    """Network / unknown errors are logged but don't raise."""
    msg, _ = _make_message()
    msg.answer = AsyncMock(side_effect=RuntimeError("net dead"))
    await _safe_answer(msg, "hi")
    # Should NOT raise; no retry needed for non-BadRequest.
    msg.answer.assert_awaited_once()


# ── _ProgressPreview status markers ─────────────────────────────────────────


async def test_progress_preview_sends_initial_analyzing() -> None:
    msg, sent = _make_message()
    pv = _ProgressPreview(msg)
    await pv.start()
    msg.answer.assert_awaited_once_with(_PROGRESS_TEXT["analyzing"])


async def test_progress_preview_edits_on_phase_transition() -> None:
    msg, sent = _make_message()
    pv = _ProgressPreview(msg)
    await pv.start()

    await pv("searching")
    sent.edit_text.assert_awaited_with(_PROGRESS_TEXT["searching"])

    await pv("fetching")
    sent.edit_text.assert_awaited_with(_PROGRESS_TEXT["fetching"])


async def test_progress_preview_dedupes_same_phase() -> None:
    """Re-firing the same phase must not edit again — avoids Telegram
    "message is not modified" errors during long tool loops."""
    msg, sent = _make_message()
    pv = _ProgressPreview(msg)
    await pv.start()

    await pv("searching")
    await pv("searching")  # dedup
    await pv("searching")  # dedup

    assert sent.edit_text.await_count == 1


async def test_progress_preview_finalize_replaces_preview_with_answer() -> None:
    msg, sent = _make_message()
    pv = _ProgressPreview(msg)
    await pv.start()
    await pv("searching")

    await pv.finalize("Final answer text")
    # Last edit must be the final answer, not a status marker.
    last_call = sent.edit_text.await_args_list[-1]
    assert last_call.args[0] == "Final answer text"


async def test_progress_preview_finalize_chunks_long_answer() -> None:
    msg, sent = _make_message()
    pv = _ProgressPreview(msg)
    await pv.start()

    # Text > 4000 chars with paragraph break — expected to send overflow
    # as a fresh answer() call.
    long_text = "A" * 3500 + "\n\n" + "B" * 1000
    await pv.finalize(long_text)

    # 1 initial answer() (start) + 1+ overflow answer()s.
    assert msg.answer.await_count >= 2


async def test_progress_preview_finalize_empty_is_noop() -> None:
    msg, sent = _make_message()
    pv = _ProgressPreview(msg)
    await pv.start()
    await pv.finalize("")
    # Only the initial placeholder was sent.
    assert msg.answer.await_count == 1


# ── stream_reasoning_reply ──────────────────────────────────────────────────


async def test_stream_reasoning_reply_edits_preview_with_thinking() -> None:
    msg, sent = _make_message()

    gen = _reasoning_gen(
        ("thinking", "Let me think..."),
        ("thinking", " step 1"),
        ("answer", "The answer is 42."),
    )

    thinking, answer = await stream_reasoning_reply(
        msg, gen, edit_interval=0.0  # flush every delta
    )

    assert thinking == "Let me think... step 1"
    assert answer == "The answer is 42."
    # Preview received edits containing the running thinking text.
    edits = [c.args[0] for c in sent.edit_text.await_args_list]
    assert any(_THINKING_HEADER in e and "step 1" in e for e in edits)


async def test_stream_reasoning_reply_sends_answer_as_new_message() -> None:
    msg, sent = _make_message()

    gen = _reasoning_gen(
        ("thinking", "reasoning..."),
        ("answer", "42"),
    )

    await stream_reasoning_reply(msg, gen)
    # Initial placeholder + 1 answer message = 2 calls.
    assert msg.answer.await_count == 2
    # The second answer() call must be the final answer text.
    second = msg.answer.await_args_list[1]
    assert second.args[0] == "42"


async def test_stream_reasoning_reply_truncates_runaway_cot() -> None:
    """Thinking > 3500 chars must be head-ellipsized in the preview
    edit so editMessageText stays under Telegram's 4096 cap."""
    msg, sent = _make_message()

    long_thinking = "thought " * 1000  # ~8000 chars
    gen = _reasoning_gen(("thinking", long_thinking), ("answer", "done"))

    await stream_reasoning_reply(msg, gen, edit_interval=0.0)

    # Last preview edit payload must start with the header and contain
    # the ellipsis prefix (truncated from the head).
    last_edit = sent.edit_text.await_args_list[-1].args[0]
    assert _THINKING_HEADER in last_edit
    assert "…" in last_edit
    assert len(last_edit) <= 4096  # Telegram max


async def test_stream_reasoning_reply_handles_no_thinking_only_answer() -> None:
    """If a model doesn't emit reasoning_content, preview stays as the
    initial placeholder and the answer is sent normally."""
    msg, sent = _make_message()

    gen = _reasoning_gen(
        ("answer", "direct answer"),
    )

    thinking, answer = await stream_reasoning_reply(msg, gen)
    assert thinking == ""
    assert answer == "direct answer"
    # No thinking ever arrived — placeholder was created but never
    # edited (header never rendered).
    assert sent.edit_text.await_count == 0


# ── agent_loop progress_cb wiring ───────────────────────────────────────────


async def test_progress_cb_fires_analyzing_on_entry(monkeypatch) -> None:
    """handle_tooled_conversation must fire `analyzing` before anything
    else so the /ask preview transitions out of the placeholder state."""
    from kycai.agents import agent_loop as al
    from tests.fake_redis import FakeRedis

    fired: list[str] = []

    async def cb(phase: str) -> None:
        fired.append(phase)

    class _EmptyChoice:
        message = type("Msg", (), {"content": "ok", "tool_calls": None})()

    class _EmptyResp:
        choices = [_EmptyChoice]

    class _ScriptClient:
        def __init__(self) -> None:
            self.chat = type("C", (), {"completions": self})()

        async def create(self, **_kwargs: Any) -> Any:
            return _EmptyResp()

    monkeypatch.setattr(al, "_resolve_client", lambda _api_key=None: (_ScriptClient(), False))

    await al.handle_tooled_conversation(
        "tg:1",
        "hi",
        redis=FakeRedis(),
        progress_cb=cb,
    )

    assert fired[0] == "analyzing"
    assert "done" in fired


async def test_progress_cb_errors_do_not_break_loop(monkeypatch) -> None:
    """A failing progress_cb must NOT raise out of the agent loop —
    UI glitches must never drop the user's answer."""
    from kycai.agents import agent_loop as al
    from tests.fake_redis import FakeRedis

    async def cb_raises(phase: str) -> None:
        raise RuntimeError("cb blew up")

    class _EmptyChoice:
        message = type("Msg", (), {"content": "survived", "tool_calls": None})()

    class _EmptyResp:
        choices = [_EmptyChoice]

    class _ScriptClient:
        def __init__(self) -> None:
            self.chat = type("C", (), {"completions": self})()

        async def create(self, **_kwargs: Any) -> Any:
            return _EmptyResp()

    monkeypatch.setattr(al, "_resolve_client", lambda _api_key=None: (_ScriptClient(), False))

    out = await al.handle_tooled_conversation(
        "tg:2",
        "hi",
        redis=FakeRedis(),
        progress_cb=cb_raises,
    )
    assert out == "survived"
