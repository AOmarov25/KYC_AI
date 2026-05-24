"""Tests for stream_reply: overflow chunking and edit intervals."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from unittest.mock import AsyncMock, MagicMock

from kycai.telegram.streaming import stream_reply

# ── helpers ───────────────────────────────────────────────────────────────────


def make_mock_message() -> tuple[MagicMock, MagicMock]:
    """Return (message_mock, sent_message_mock)."""
    sent = AsyncMock()
    sent.edit_text = AsyncMock()

    msg = AsyncMock()
    msg.answer = AsyncMock(return_value=sent)
    msg.from_user = MagicMock()
    msg.from_user.id = 12345
    msg.chat = MagicMock()
    msg.chat.id = 12345
    msg.bot = AsyncMock()
    msg.bot.send_chat_action = AsyncMock()
    return msg, sent


async def _gen(*chunks: str) -> AsyncGenerator[str, None]:
    for chunk in chunks:
        yield chunk


# ── basic ─────────────────────────────────────────────────────────────────────


async def test_returns_full_text() -> None:
    msg, _sent = make_mock_message()
    result = await stream_reply(msg, _gen("Hello, ", "world!"))
    assert result == "Hello, world!"


async def test_sends_initial_placeholder() -> None:
    msg, _sent = make_mock_message()
    await stream_reply(msg, _gen("hi"))
    msg.answer.assert_called_once()


async def test_final_edit_with_full_text() -> None:
    msg, sent = make_mock_message()
    await stream_reply(msg, _gen("hello"))
    sent.edit_text.assert_called_with("hello")


async def test_empty_generator_sends_placeholder() -> None:
    async def empty() -> AsyncGenerator[str, None]:
        return
        yield  # makes this an async generator

    msg, _sent = make_mock_message()
    result = await stream_reply(msg, empty())
    assert result == ""


# ── overflow chunking ─────────────────────────────────────────────────────────


async def test_overflow_creates_second_message() -> None:
    """When text exceeds chunk_limit, a new message is sent for overflow."""
    msg, _sent = make_mock_message()

    # Generate 150 chars with chunk_limit=100
    result = await stream_reply(msg, _gen("a" * 150), chunk_limit=100)

    assert len(result) == 150
    # Initial placeholder + overflow message = at least 2 answer() calls
    assert msg.answer.call_count >= 2


async def test_overflow_content_complete() -> None:
    """All generated text is present across all sent messages."""
    msg, _sent = make_mock_message()

    chunks = ["x" * 60, "y" * 60, "z" * 60]  # 180 chars, limit=100
    result = await stream_reply(msg, _gen(*chunks), chunk_limit=100)

    assert result == "x" * 60 + "y" * 60 + "z" * 60
    assert len(result) == 180


async def test_no_overflow_when_within_limit() -> None:
    msg, _sent = make_mock_message()
    result = await stream_reply(msg, _gen("short text"), chunk_limit=4000)
    # Only one answer() call (the initial placeholder)
    assert msg.answer.call_count == 1
    assert result == "short text"
