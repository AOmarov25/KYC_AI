from aiogram import BaseMiddleware
from aiogram.types import Message, CallbackQuery
from typing import Callable, Dict, Any, Awaitable
from app.config import Config


class AdminMiddleware(BaseMiddleware):

    async def __call__(
        self,
        handler: Callable[[Any, Dict[str, Any]], Awaitable[Any]],
        event: Any,
        data: Dict[str, Any],
    ):

        user = getattr(event, "from_user", None)

        if not user:
            return None

        if user.id not in Config.ADMIN_IDS:
            if isinstance(event, CallbackQuery):
                await event.answer("Access denied", show_alert=True)
            elif isinstance(event, Message):
                await event.answer("Access denied")
            return None

        return await handler(event, data)