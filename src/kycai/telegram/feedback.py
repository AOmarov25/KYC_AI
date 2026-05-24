"""Telegram /feedback command — collect user feedback and broadcast to admins."""

from __future__ import annotations

from html import escape as _html_escape
from typing import Any

import structlog
from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from kycai.config.settings import Settings

log = structlog.get_logger(__name__)


def _format_admin_notice(message: Message, text: str) -> str:
    user = message.from_user
    tid = user.id if user else 0
    parts = [f"<b>📨 Новый отзыв</b> от <code>{tid}</code>"]
    if user and user.username:
        parts[0] += f" (@{_html_escape(user.username)})"
    elif user and (user.full_name or "").strip():
        parts[0] += f" ({_html_escape(user.full_name)})"
    parts.append("")
    parts.append(_html_escape(text))
    return "\n".join(parts)


def create_feedback_router() -> Router:
    router = Router(name="feedback")

    @router.message(Command("feedback"))
    async def feedback_handler(
        message: Message, redis: Any, settings: Settings
    ) -> None:
        tid = message.from_user.id  # type: ignore[union-attr]
        text = (message.text or "").replace("/feedback", "", 1).strip()

        if not text:
            await message.answer(
                "Отправьте отзыв после команды:\n<code>/feedback Ваш текст</code>"
            )
            return

        await redis.lpush("feedback:list", f"{tid}:{text}")

        notice = _format_admin_notice(message, text)
        delivered = 0
        failed = 0
        admin_ids = list(settings.admin_telegram_ids or [])
        for admin_id in admin_ids:
            try:
                await message.bot.send_message(
                    chat_id=admin_id,
                    text=notice,
                    disable_web_page_preview=True,
                )
                delivered += 1
            except Exception as exc:  # noqa: BLE001
                failed += 1
                log.warning(
                    "feedback_delivery_failed",
                    admin_id=admin_id,
                    error=str(exc),
                )

        await message.answer("Спасибо за отзыв! \U0001f64f")
        log.info(
            "feedback_received",
            tid=tid,
            text=text[:100],
            admins_total=len(admin_ids),
            delivered=delivered,
            failed=failed,
        )

    return router
