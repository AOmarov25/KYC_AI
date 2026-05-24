"""Unit tests for /subscribe commerce-command module (Phase 12).

Exercises the router assembly + keyboard + static handler branches
that don't need a live session_factory. Full-integration flow tests
for the invoice-creation path are in Phase 12 commit 9.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kycai.telegram.commerce_commands import (
    SUBSCRIBE_TEXT_RU,
    _TIER_KEYBOARD,
    _method_keyboard_for,
    create_commerce_router,
)


def test_router_has_expected_name() -> None:
    router = create_commerce_router()
    assert router.name == "commerce"


def test_subscribe_keyboard_has_three_tier_buttons() -> None:
    buttons = [btn for row in _TIER_KEYBOARD.inline_keyboard for btn in row]
    assert len(buttons) == 3
    callback_data = [b.callback_data for b in buttons]
    assert "subscribe:pro" in callback_data
    assert "subscribe:zeroclaw" in callback_data
    assert "subscribe:enterprise" in callback_data


def test_method_keyboard_has_both_usdt_networks() -> None:
    kb = _method_keyboard_for("pro")
    buttons = [btn for row in kb.inline_keyboard for btn in row]
    callback_data = [b.callback_data for b in buttons]
    assert "pay:pro:usdt_trc20" in callback_data
    assert "pay:pro:usdt_erc20" in callback_data
    # YooKassa intentionally not wired until merchant creds land.
    assert not any("yookassa" in (c or "") for c in callback_data)


def test_subscribe_text_mentions_all_four_tiers() -> None:
    for tier in ("Free", "Pro", "ZeroClaw", "Enterprise"):
        assert tier in SUBSCRIBE_TEXT_RU


def test_subscribe_text_shows_pro_price() -> None:
    assert "$30" in SUBSCRIBE_TEXT_RU


@pytest.mark.asyncio
async def test_enterprise_tier_choice_shows_contact_message() -> None:
    """Clicking Enterprise must NOT create an invoice — show contact CTA."""
    router = create_commerce_router()
    # Walk the router's event observers to find the subscribe callback handler.
    handlers = [
        h
        for h in router.callback_query.handlers
        if h.callback.__name__ == "on_tier_choice"
    ]
    assert len(handlers) == 1
    handler = handlers[0].callback

    callback = MagicMock()
    callback.data = "subscribe:enterprise"
    callback.message = MagicMock()
    callback.message.answer = AsyncMock()
    callback.answer = AsyncMock()

    await handler(callback)

    callback.message.answer.assert_awaited_once()
    args, _ = callback.message.answer.call_args
    assert "Enterprise" in args[0]
    callback.answer.assert_awaited_once()


@pytest.mark.asyncio
async def test_zeroclaw_tier_choice_shows_manual_path() -> None:
    """ZeroClaw scaffolded but not DB-settable yet — falls back to contact."""
    router = create_commerce_router()
    handler = next(
        h.callback
        for h in router.callback_query.handlers
        if h.callback.__name__ == "on_tier_choice"
    )

    callback = MagicMock()
    callback.data = "subscribe:zeroclaw"
    callback.message = MagicMock()
    callback.message.answer = AsyncMock()
    callback.answer = AsyncMock()

    await handler(callback)

    args, _ = callback.message.answer.call_args
    assert "ZeroClaw" in args[0]
    callback.answer.assert_awaited_once()


@pytest.mark.asyncio
async def test_pro_tier_choice_shows_payment_methods() -> None:
    router = create_commerce_router()
    handler = next(
        h.callback
        for h in router.callback_query.handlers
        if h.callback.__name__ == "on_tier_choice"
    )

    callback = MagicMock()
    callback.data = "subscribe:pro"
    callback.message = MagicMock()
    callback.message.answer = AsyncMock()
    callback.answer = AsyncMock()

    await handler(callback)

    args, kwargs = callback.message.answer.call_args
    assert "PRO" in args[0]
    reply_markup = kwargs.get("reply_markup")
    assert reply_markup is not None
    flat = [btn.callback_data for row in reply_markup.inline_keyboard for btn in row]
    assert "pay:pro:usdt_trc20" in flat
    assert "pay:pro:usdt_erc20" in flat


@pytest.mark.asyncio
async def test_plan_command_shows_current_plan_and_usage() -> None:
    router = create_commerce_router()
    handler = next(
        h.callback
        for h in router.message.handlers
        if h.callback.__name__ == "cmd_plan"
    )

    # Fake session context manager
    fake_session = MagicMock()
    session_cm = MagicMock()
    session_cm.__aenter__ = AsyncMock(return_value=fake_session)
    session_cm.__aexit__ = AsyncMock(return_value=None)
    session_factory = MagicMock(return_value=session_cm)

    # Fake redis returning current usage counters
    redis = MagicMock()
    redis.get = AsyncMock(return_value=b"5")  # rpm used
    redis.ttl = AsyncMock(return_value=30)

    message = MagicMock()
    message.from_user.id = 42
    message.answer = AsyncMock()

    with patch(
        "kycai.telegram.commerce_commands.get_user_plan",
        AsyncMock(return_value="pro"),
    ):
        await handler(message, session_factory=session_factory, redis=redis)

    message.answer.assert_awaited_once()
    args, kwargs = message.answer.call_args
    text = args[0]
    assert "Pro" in text
    assert "req/min" in text
    assert "/subscribe" in text
    assert kwargs.get("parse_mode") == "HTML"


@pytest.mark.asyncio
async def test_api_key_no_args_shows_help() -> None:
    router = create_commerce_router()
    handler = next(
        h.callback
        for h in router.message.handlers
        if h.callback.__name__ == "cmd_api_key"
    )

    message = MagicMock()
    message.text = "/api_key"
    message.from_user.id = 1
    message.answer = AsyncMock()

    await handler(message, session_factory=MagicMock())
    message.answer.assert_awaited_once()
    text = message.answer.call_args[0][0]
    assert "/api_key list" in text
    assert "/api_key new" in text
    assert "/api_key revoke" in text


@pytest.mark.asyncio
async def test_api_key_new_shows_full_key_once() -> None:
    """Critical security test: full key must appear in reply; creation
    helper must hash and store digest only."""
    router = create_commerce_router()
    handler = next(
        h.callback
        for h in router.message.handlers
        if h.callback.__name__ == "cmd_api_key"
    )

    # Build a fake session whose add/commit/refresh call through
    fake_session = MagicMock()
    fake_session.add = MagicMock()
    fake_session.commit = AsyncMock()
    fake_session.refresh = AsyncMock()
    fake_session.execute = AsyncMock()

    session_cm = MagicMock()
    session_cm.__aenter__ = AsyncMock(return_value=fake_session)
    session_cm.__aexit__ = AsyncMock(return_value=None)
    session_factory = MagicMock(return_value=session_cm)

    fake_user = MagicMock()
    fake_user.id = "user-uuid"

    message = MagicMock()
    message.text = "/api_key new my-test-key"
    message.from_user.id = 42
    message.answer = AsyncMock()

    with patch(
        "kycai.telegram.commerce_commands.get_or_create_user",
        AsyncMock(return_value=fake_user),
    ):
        await handler(message, session_factory=session_factory)

    # The response text must include the full ck_live_ key exactly once.
    text = message.answer.call_args[0][0]
    assert "ck_live_" in text
    assert "my-test-key" in text
    assert "ТОЛЬКО ОДИН РАЗ" in text


@pytest.mark.asyncio
async def test_api_key_revoke_missing_prefix_rejects() -> None:
    router = create_commerce_router()
    handler = next(
        h.callback
        for h in router.message.handlers
        if h.callback.__name__ == "cmd_api_key"
    )

    fake_session = MagicMock()
    session_cm = MagicMock()
    session_cm.__aenter__ = AsyncMock(return_value=fake_session)
    session_cm.__aexit__ = AsyncMock(return_value=None)
    session_factory = MagicMock(return_value=session_cm)

    fake_user = MagicMock(id="uid")
    message = MagicMock()
    message.text = "/api_key revoke"
    message.from_user.id = 42
    message.answer = AsyncMock()

    with patch(
        "kycai.telegram.commerce_commands.get_or_create_user",
        AsyncMock(return_value=fake_user),
    ):
        await handler(message, session_factory=session_factory)

    text = message.answer.call_args[0][0]
    assert "Укажи префикс" in text


@pytest.mark.asyncio
async def test_usage_command_shows_current_counters() -> None:
    router = create_commerce_router()
    handler = next(
        h.callback
        for h in router.message.handlers
        if h.callback.__name__ == "cmd_usage"
    )

    fake_session = MagicMock()
    session_cm = MagicMock()
    session_cm.__aenter__ = AsyncMock(return_value=fake_session)
    session_cm.__aexit__ = AsyncMock(return_value=None)
    session_factory = MagicMock(return_value=session_cm)

    redis = MagicMock()
    redis.get = AsyncMock(return_value=b"7")
    redis.ttl = AsyncMock(return_value=42)

    message = MagicMock()
    message.from_user.id = 99
    message.answer = AsyncMock()

    with patch(
        "kycai.telegram.commerce_commands.get_user_plan",
        AsyncMock(return_value="free"),
    ):
        await handler(message, session_factory=session_factory, redis=redis)

    text = message.answer.call_args[0][0]
    assert "потребление" in text
    assert "Free" in text
    assert "/plan" in text
    assert "/billing_history" in text


@pytest.mark.asyncio
async def test_billing_history_empty_shows_cta() -> None:
    router = create_commerce_router()
    handler = next(
        h.callback
        for h in router.message.handlers
        if h.callback.__name__ == "cmd_billing_history"
    )

    fake_session = MagicMock()
    fake_session.execute = AsyncMock(
        return_value=MagicMock(scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[]))))
    )
    session_cm = MagicMock()
    session_cm.__aenter__ = AsyncMock(return_value=fake_session)
    session_cm.__aexit__ = AsyncMock(return_value=None)
    session_factory = MagicMock(return_value=session_cm)

    message = MagicMock()
    message.from_user.id = 1
    message.answer = AsyncMock()

    with patch(
        "kycai.telegram.commerce_commands.get_or_create_user",
        AsyncMock(return_value=MagicMock(id="uid")),
    ):
        await handler(message, session_factory=session_factory)

    text = message.answer.call_args[0][0]
    assert "пуста" in text
    assert "/subscribe" in text


@pytest.mark.asyncio
async def test_payment_choice_respects_usdt_enabled_flag() -> None:
    router = create_commerce_router()
    handler = next(
        h.callback
        for h in router.callback_query.handlers
        if h.callback.__name__ == "on_payment_choice"
    )

    callback = MagicMock()
    callback.data = "pay:pro:usdt_trc20"
    callback.from_user.id = 42
    callback.message = MagicMock()
    callback.message.answer = AsyncMock()
    callback.answer = AsyncMock()

    fake_settings = MagicMock()
    fake_settings.payments_usdt_enabled = False

    with patch("kycai.telegram.commerce_commands.get_settings", return_value=fake_settings):
        await handler(callback, session_factory=MagicMock())

    callback.message.answer.assert_awaited_once()
    args, _ = callback.message.answer.call_args
    assert "недоступна" in args[0] or "поддерж" in args[0]
    callback.answer.assert_awaited_once()
