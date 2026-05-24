"""Chaos-oriented Telegram behavior tests (mock-driven)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from kycai.telegram.middleware import ObservabilityMiddleware
from kycai.telegram.streaming import stream_reply


async def _slow_gen(*chunks: str, delay_s: float = 0.01) -> AsyncGenerator[str, None]:
    for c in chunks:
        await asyncio.sleep(delay_s)
        yield c


@pytest.mark.asyncio
async def test_stream_reply_with_long_processing_still_completes() -> None:
    sent = AsyncMock()
    sent.edit_text = AsyncMock()

    msg = AsyncMock()
    msg.answer = AsyncMock(return_value=sent)
    msg.chat = SimpleNamespace(id=1)
    msg.bot = AsyncMock()
    msg.bot.send_chat_action = AsyncMock()

    text = await stream_reply(msg, _slow_gen("a", "b", "c", delay_s=0.02), edit_interval=0.01)

    assert text == "abc"
    assert msg.answer.await_count >= 1


@pytest.mark.asyncio
async def test_stream_reply_telegram_api_loss_does_not_crash_mid_stream() -> None:
    sent = AsyncMock()
    sent.edit_text = AsyncMock(side_effect=Exception("telegram disconnected"))

    msg = AsyncMock()
    msg.answer = AsyncMock(return_value=sent)
    msg.chat = SimpleNamespace(id=1)
    msg.bot = AsyncMock()
    msg.bot.send_chat_action = AsyncMock(side_effect=Exception("network down"))

    out = await stream_reply(msg, _slow_gen("hello", " ", "world"))
    assert out == "hello world"


@pytest.mark.asyncio
async def test_observability_middleware_propagates_handler_failure() -> None:
    mw = ObservabilityMiddleware()
    event = SimpleNamespace(from_user=SimpleNamespace(id=42))

    async def _handler(_event, _data):
        raise RuntimeError("middleware chain failure")

    with pytest.raises(RuntimeError, match="middleware chain failure"):
        await mw(_handler, event, {})
