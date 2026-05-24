from aiogram import BaseMiddleware
from aiogram.types import Message, CallbackQuery
from datetime import datetime
import logging

from app.database.db import get_user, update_last_active

logger = logging.getLogger(__name__)


# ================= TRANSLATIONS =================

TRANSLATIONS = {
    "ru": {
        "access_denied": "Доступ ограничен."
    },
    "en": {
        "access_denied": "Access restricted."
    }
}


def t(lang: str, key: str) -> str:
    return TRANSLATIONS.get(lang, TRANSLATIONS["en"]).get(key, key)


# ================= SUBSCRIPTION MIDDLEWARE =================

class SubscriptionMiddleware(BaseMiddleware):

    async def __call__(self, handler, event, data):

        if not isinstance(event, (Message, CallbackQuery)):
            return await handler(event, data)

        if not event.from_user:
            return await handler(event, data)

        user_id = event.from_user.id

        try:
            user = await get_user(user_id)  # ✅ ВАЖНО — await
        except Exception as e:
            logger.exception(f"DB error in SubscriptionMiddleware: {e}")
            return await handler(event, data)

        if not user:
            return await handler(event, data)

        try:
            await update_last_active(user_id)
        except Exception:
            pass

        lang = user.get("language") or "ru"

        # ================= BAN CHECK =================

        if user.get("banned"):

            try:
                if isinstance(event, Message):
                    await event.answer(t(lang, "access_denied"))

                elif isinstance(event, CallbackQuery):
                    await event.answer(
                        t(lang, "access_denied"),
                        show_alert=True
                    )
            except Exception:
                logger.exception("Failed to send banned message")

            return None

        # ================= SUBSCRIPTION CHECK =================
        # Сейчас подписка рассчитывается динамически в get_user().
        # Здесь мы просто можем использовать статус.

        if user.get("subscription") in {"premium", "enterprise"}:
            data["is_premium"] = True
        else:
            data["is_premium"] = False

        return await handler(event, data)
