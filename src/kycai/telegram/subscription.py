"""Telegram /upgrade command — show plan upgrade options."""

from __future__ import annotations

from typing import Any

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import Message, PreCheckoutQuery

from kycai.config import get_settings
from kycai.db.queries import get_user_plan

PAYMENTS_DISABLED_TEXT = (
    "💳 <b>Оплата временно отключена</b>\n\n"
    "Извините — сейчас приём платежей на паузе, тарифы и продление "
    "подписок недоступны.\n\n"
    "Как только оплата вернётся, всё снова появится здесь.\n"
    "Спасибо за терпение! 🙏"
)

ALREADY_PRO = "Вы уже на плане <b>{plan}</b>! Спасибо за поддержку. 🎉"

PRO_STARS_PRICE = 250
ZEROCLAW_STARS_PRICE = 999


def _provider_token_for(currency: str) -> str:
    settings = get_settings()
    token = settings.telegram_provider_token.strip()

    # Telegram Stars (XTR) must be sent with empty provider_token.
    if currency == "XTR":
        if token:
            raise ValueError("TELEGRAM_PROVIDER_TOKEN must be empty for XTR (Telegram Stars)")
        return ""

    if not token:
        raise ValueError("TELEGRAM_PROVIDER_TOKEN is required for non-XTR payments")
    return token


def create_subscription_router() -> Router:
    router = Router(name="subscription")

    @router.message(Command("upgrade"))
    async def upgrade_handler(message: Message, redis: Any) -> None:
        tid = message.from_user.id  # type: ignore[union-attr]
        plan = await get_user_plan(None, redis, tid)

        if plan in ("pro", "zeroclaw", "enterprise"):
            await message.answer(ALREADY_PRO.format(plan=plan))
        else:
            await message.answer(PAYMENTS_DISABLED_TEXT)

    @router.message(Command("pay_pro"))
    async def pay_pro(message: Message) -> None:
        await message.answer(PAYMENTS_DISABLED_TEXT)

    @router.message(Command("pay_zeroclaw"))
    async def pay_zeroclaw(message: Message) -> None:
        await message.answer(PAYMENTS_DISABLED_TEXT)

    @router.pre_checkout_query()
    async def pre_checkout(query: PreCheckoutQuery) -> None:
        await query.answer(ok=True)

    @router.message(F.successful_payment)
    async def successful_payment(message: Message, redis: Any) -> None:
        tid = message.from_user.id  # type: ignore[union-attr]
        payload = message.successful_payment.invoice_payload  # type: ignore[union-attr]

        plan = "pro" if "pro" in payload else "zeroclaw"
        await redis.set(f"plan:{tid}", plan, ex=86400 * 30)

        await message.answer(
            f"✅ Оплата принята! Ваш план: <b>{plan}</b>\nДействует 30 дней. Спасибо! 🎉"
        )

    return router
