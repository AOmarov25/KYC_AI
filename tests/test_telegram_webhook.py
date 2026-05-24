from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest


@pytest.mark.asyncio
async def test_webhook_route_disabled_outside_webhook_mode(client) -> None:
    resp = await client.post("/telegram/webhook", json={"update_id": 1})
    assert resp.status_code == 404
    assert resp.json() == {"detail": "telegram webhook disabled"}


@pytest.mark.asyncio
async def test_webhook_route_rejects_invalid_secret(client_factory) -> None:
    bot = MagicMock()
    bot.set_webhook = AsyncMock()
    bot.session.close = AsyncMock()
    dispatcher = MagicMock()
    dispatcher.feed_update = AsyncMock()

    with (
        patch("kycai.main.create_bot", return_value=bot),
        patch("kycai.main.create_dispatcher", return_value=dispatcher),
    ):
        async with client_factory(
            {
                "TELEGRAM_BOT_TOKEN": "test-bot-token",
                "TELEGRAM_MODE": "webhook",
                "TELEGRAM_WEBHOOK_URL": "https://example.com",
                "TELEGRAM_WEBHOOK_SECRET": "expected-secret",
            }
        ) as client:
            resp = await client.post(
                "/telegram/webhook",
                json={"update_id": 1},
                headers={"X-Telegram-Bot-Api-Secret-Token": "wrong-secret"},
            )

    assert resp.status_code == 403
    assert resp.json() == {"detail": "forbidden"}
    dispatcher.feed_update.assert_not_awaited()


@pytest.mark.asyncio
async def test_webhook_route_feeds_update_and_registers_webhook(client_factory) -> None:
    bot = MagicMock()
    bot.set_webhook = AsyncMock()
    bot.session.close = AsyncMock()
    dispatcher = MagicMock()
    dispatcher.feed_update = AsyncMock()
    dispatcher.resolve_used_update_types.return_value = ["message"]

    with (
        patch("kycai.main.create_bot", return_value=bot),
        patch("kycai.main.create_dispatcher", return_value=dispatcher),
    ):
        async with client_factory(
            {
                "TELEGRAM_BOT_TOKEN": "test-bot-token",
                "TELEGRAM_MODE": "webhook",
                "TELEGRAM_WEBHOOK_URL": "https://example.com/base",
                "TELEGRAM_WEBHOOK_SECRET": "expected-secret",
            }
        ) as client:
            resp = await client.post(
                "/telegram/webhook",
                json={"update_id": 1},
                headers={"X-Telegram-Bot-Api-Secret-Token": "expected-secret"},
            )

    assert resp.status_code == 200
    assert resp.json() == {"status": "accepted"}
    bot.set_webhook.assert_awaited_once_with(
        url="https://example.com/base/telegram/webhook",
        secret_token="expected-secret",
        drop_pending_updates=True,
        allowed_updates=["message"],
    )
    dispatcher.feed_update.assert_awaited_once()
    bot.session.close.assert_awaited()
