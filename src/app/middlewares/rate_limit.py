import time
from aiogram import BaseMiddleware
from aiogram.types import Message, CallbackQuery, TelegramObject


def _safe_get_user_id(obj) -> int | None:
    try:
        user = getattr(obj, "from_user", None)
        return getattr(user, "id", None) if user else None
    except AttributeError:
        return None


def _get_event_and_user(event: TelegramObject):
    """Из Update достаём вложенное событие и user_id. Не полагаемся на isinstance из-за Update."""
    try:
        # Проверяем, что это похоже на Update (есть вложенные поля)
        msg = getattr(event, "message", None)
        edited = getattr(event, "edited_message", None)
        cb = getattr(event, "callback_query", None)
        inline = getattr(event, "inline_query", None)
    except AttributeError:
        msg = edited = cb = inline = None

    inner = msg or edited or cb or inline
    if inner is not None:
        return inner, _safe_get_user_id(inner)
    # Уже Message / CallbackQuery и т.д.
    return event, _safe_get_user_id(event)


class RateLimitMiddleware(BaseMiddleware):
    """Отдельные лимиты для сообщений и callback, защита от флуда."""

    def __init__(self, message_limit: float = 0.7, callback_limit: float = 0.3):
        self.message_limit = message_limit
        self.callback_limit = callback_limit
        self._last_message: dict[int, float] = {}
        self._last_callback: dict[int, float] = {}

    async def __call__(self, handler, event: TelegramObject, data: dict):
        inner, user_id = _get_event_and_user(event)
        if not user_id or inner is None:
            return await handler(event, data)

        now = time.time()

        if isinstance(inner, Message):
            last = self._last_message.get(user_id, 0)
            if now - last < self.message_limit:
                return
            self._last_message[user_id] = now
        elif isinstance(inner, CallbackQuery):
            last = self._last_callback.get(user_id, 0)
            if now - last < self.callback_limit:
                try:
                    await inner.answer()
                except Exception:
                    pass
                return
            self._last_callback[user_id] = now

        return await handler(event, data)
