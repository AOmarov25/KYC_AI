"""Unit tests for kycai.billing.notifications (Phase 12)."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from kycai.billing.notifications import notify_plan_upgraded


@pytest.mark.asyncio
async def test_notify_plan_upgraded_happy_path() -> None:
    bot = AsyncMock()
    bot.send_message = AsyncMock()

    ok = await notify_plan_upgraded(
        bot,
        telegram_id=123456,
        old_plan="free",
        new_plan="pro",
    )

    assert ok is True
    bot.send_message.assert_awaited_once()
    args, kwargs = bot.send_message.call_args
    # First arg is the telegram id, second is the message text.
    assert args[0] == 123456
    text = args[1]
    assert "Free" in text
    assert "Pro" in text
    assert "/plan" in text
    assert kwargs.get("parse_mode") == "HTML"


@pytest.mark.asyncio
async def test_notify_plan_upgraded_unknown_plan_labels_fallback_to_code() -> None:
    bot = AsyncMock()
    bot.send_message = AsyncMock()

    await notify_plan_upgraded(
        bot,
        telegram_id=42,
        old_plan="pro",
        new_plan="mystery_tier",
    )
    args, _ = bot.send_message.call_args
    assert "mystery_tier" in args[1]


@pytest.mark.asyncio
async def test_notify_plan_upgraded_swallows_bot_errors() -> None:
    bot = AsyncMock()
    bot.send_message = AsyncMock(side_effect=RuntimeError("Telegram API error"))

    ok = await notify_plan_upgraded(
        bot,
        telegram_id=1,
        old_plan="free",
        new_plan="pro",
    )
    assert ok is False
    bot.send_message.assert_awaited_once()


@pytest.mark.asyncio
async def test_notify_plan_upgraded_zeroclaw_label() -> None:
    bot = AsyncMock()
    bot.send_message = AsyncMock()

    await notify_plan_upgraded(
        bot,
        telegram_id=1,
        old_plan="pro",
        new_plan="zeroclaw",
    )
    args, _ = bot.send_message.call_args
    assert "Pro" in args[1]
    assert "ZeroClaw" in args[1]
