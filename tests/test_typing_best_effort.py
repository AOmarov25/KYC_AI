"""Tests for best-effort resilience in stream_reply."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from unittest.mock import AsyncMock, MagicMock

import pytest

from kycai.telegram.streaming import stream_reply


def make_mock_message() -> tuple[MagicMock, MagicMock]:
    sent = AsyncMock()
    sent.edit_text = AsyncMock()
    msg = AsyncMock()
    msg.answer = AsyncMock(return_value=sent)
    msg.from_user = MagicMock()
    msg.from_user.id = 42
    msg.chat = MagicMock()
    msg.chat.id = 42
    msg.bot = AsyncMock()
    msg.bot.send_chat_action = AsyncMock()
    return msg, sent


async def _gen(*chunks: str) -> AsyncGenerator[str, None]:
    for chunk in chunks:
        yield chunk


# ── resilience ────────────────────────────────────────────────────────────────


async def test_edit_failure_does_not_raise() -> None:
    """If edit_text raises, stream_reply must still return the full text."""
    msg, sent = make_mock_message()
    sent.edit_text = AsyncMock(side_effect=Exception("Telegram error"))

    result = await stream_reply(msg, _gen("hello world"))
    assert result == "hello world"


async def test_typing_action_failure_does_not_raise() -> None:
    """If send_chat_action raises, stream_reply must still complete normally."""
    msg, _sent = make_mock_message()
    msg.bot.send_chat_action = AsyncMock(side_effect=Exception("network error"))

    result = await stream_reply(msg, _gen("hello"))
    assert result == "hello"


async def test_initial_answer_failure_propagates() -> None:
    """If the very first answer() fails, the error should propagate (not swallowed)."""
    msg, _sent = make_mock_message()
    msg.answer = AsyncMock(side_effect=Exception("cannot send"))

    with pytest.raises(Exception, match="cannot send"):
        await stream_reply(msg, _gen("hello"))
