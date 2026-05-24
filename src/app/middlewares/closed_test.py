from __future__ import annotations

from typing import Any, Awaitable, Callable, Dict

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message

from app.config import Config
from app.database.db import get_closed_test_access_status
from app.services import admin_service


class ClosedTestMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[Any, Dict[str, Any]], Awaitable[Any]],
        event: Any,
        data: Dict[str, Any],
    ) -> Any:
        if not Config.closed_test_enabled():
            return await handler(event, data)

        user = getattr(event, "from_user", None)
        if not user:
            return await handler(event, data)

        if admin_service.has_access(user.id):
            return await handler(event, data)

        status = await get_closed_test_access_status(user.id)
        if status == "active":
            return await handler(event, data)

        if isinstance(event, Message):
            text = (event.text or "").strip()
            if status == "expired":
                await event.answer(
                    "⛔ Ваш trial Enterprise в closed-test истёк.\n"
                    "Доступ к боту полностью отключён."
                )
                return None
            if text.startswith("/start") or text.startswith("/code"):
                return await handler(event, data)
            await event.answer(
                "🔒 Бот в режиме closed-test.\n"
                "Введите код доступа командой /code YOUR_CODE.\n"
                "После активации вы получите Enterprise на 3 дня бесплатно."
            )
            return None

        if isinstance(event, CallbackQuery):
            if status == "expired":
                await event.answer("Trial истёк: доступ отключён.", show_alert=True)
            else:
                await event.answer("Доступ только по коду доступа", show_alert=True)
            return None

        return await handler(event, data)
