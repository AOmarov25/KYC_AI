"""Telegram /zeroclaw command — FSM for collecting BotFather token and provisioning."""

from __future__ import annotations

from typing import Any

import structlog
from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from kycai.zeroclaw.token_validator import (
    TokenValidationError,
    validate_token_format,
    validate_token_online,
)

log = structlog.get_logger(__name__)


class ZeroClawSetup(StatesGroup):
    """FSM states for ZeroClaw provisioning."""

    waiting_for_token = State()
    confirming = State()


# ── handlers ──────────────────────────────────────────────────────────────────


async def handle_zeroclaw_start(message: Message, state: FSMContext) -> None:
    """/zeroclaw — show description and ask for token."""
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Подключить ZeroClaw", callback_data="zc_start")],
            [InlineKeyboardButton(text="Отмена", callback_data="zc_cancel")],
        ]
    )
    await message.answer(
        "🦞 **ZeroClaw KycAI**\n\n"
        "Персональный AI-ассистент на вашем собственном Telegram-боте.\n"
        "Полный доступ к инструментам, памяти и автономной работе.\n\n"
        "Для подключения вам понадобится токен BotFather.\n"
        "Создайте бота: @BotFather → /newbot",
        reply_markup=kb,
        parse_mode="Markdown",
    )


async def handle_zc_start_callback(callback: CallbackQuery, state: FSMContext) -> None:
    """User confirmed — ask for token."""
    await callback.answer()
    await callback.message.answer(  # type: ignore[union-attr]
        "Отправьте токен BotFather.\nФормат: `123456789:AABBccDDeeFFggHH...`",
        parse_mode="Markdown",
    )
    await state.set_state(ZeroClawSetup.waiting_for_token)


async def handle_zc_cancel_callback(callback: CallbackQuery, state: FSMContext) -> None:
    """User cancelled."""
    await callback.answer()
    await state.clear()
    await callback.message.answer("Отменено.")  # type: ignore[union-attr]


async def handle_token_received(
    message: Message,
    state: FSMContext,
    zeroclaw_service: Any,
) -> None:
    """Validate and provision ZeroClaw with the received token."""
    token = (message.text or "").strip()
    tid: int = message.from_user.id  # type: ignore[union-attr]

    # Format check
    if not validate_token_format(token):
        await message.answer(
            "❌ Неверный формат токена.\nФормат: `123456789:AABBccDDeeFFggHH...`",
            parse_mode="Markdown",
        )
        return

    # Online validation
    await message.answer("⏳ Проверяю токен...")
    try:
        bot_info = await validate_token_online(token)
    except TokenValidationError as exc:
        await message.answer(f"❌ {exc}")
        return

    bot_username = bot_info.get("username", "unknown")

    # Provision
    await message.answer(f"✅ Бот @{bot_username} найден. Запускаю ZeroClaw...")
    try:
        await zeroclaw_service.provision(
            user_tid=tid,
            bot_token=token,
            bot_username=bot_username,
        )
        await message.answer(
            f"🦞 ZeroClaw запущен!\n\n"
            f"Ваш бот: @{bot_username}\n"
            f"Статус: запускается...\n\n"
            f"Через минуту бот начнёт отвечать на сообщения."
        )
    except Exception as exc:
        log.error("zeroclaw_provision_failed", tid=tid, error=str(exc))
        await message.answer("❌ Не удалось запустить ZeroClaw. Попробуйте позже.")

    await state.clear()


# ── router factory ────────────────────────────────────────────────────────────


def create_zeroclaw_router() -> Router:
    """Return a Router with /zeroclaw FSM registered."""
    router = Router(name="zeroclaw")

    router.message.register(handle_zeroclaw_start, Command("zeroclaw"))
    router.callback_query.register(handle_zc_start_callback, F.data == "zc_start")
    router.callback_query.register(handle_zc_cancel_callback, F.data == "zc_cancel")
    router.message.register(handle_token_received, ZeroClawSetup.waiting_for_token)

    return router
