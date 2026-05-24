import traceback
import logging

from aiogram import BaseMiddleware, Bot
from aiogram.types import Message, CallbackQuery

from app.database.db import get_user
from app.config import Config

logger = logging.getLogger(__name__)

MAX_TRACEBACK_LEN = 3500


class ErrorMiddleware(BaseMiddleware):
    def __init__(self, bot: Bot | None = None):
        self.bot = bot

    async def __call__(self, handler, event, data):
        try:
            return await handler(event, data)

        except Exception as e:
            logger.exception(f"Unhandled error: {e}")
            tb = traceback.format_exc()
            if len(tb) > MAX_TRACEBACK_LEN:
                tb = tb[-MAX_TRACEBACK_LEN:]

            # Резервная отправка логов админам
            bot = self.bot or data.get("bot")
            if bot and Config.ADMIN_IDS:
                for admin_id in Config.ADMIN_IDS[:1]:
                    try:
                        await bot.send_message(
                            admin_id,
                            f"⚠ Ошибка в боте:\n<pre>{tb[:1000]}</pre>",
                        )
                        break
                    except Exception:
                        pass

            try:
                user_id = None
                if isinstance(event, Message):
                    user_id = event.from_user.id if event.from_user else None
                elif isinstance(event, CallbackQuery):
                    user_id = event.from_user.id if event.from_user else None

                lang = "ru"
                if user_id:
                    user = await get_user(user_id)
                    if user and user.get("language") == "en":
                        lang = "en"

                if isinstance(event, Message):
                    if lang == "en":
                        await event.answer("⚠ An error occurred. Please try again later.")
                    else:
                        await event.answer("⚠ Произошла ошибка. Попробуйте позже.")

                elif isinstance(event, CallbackQuery):
                    if lang == "en":
                        await event.answer("⚠ An error occurred.", show_alert=True)
                    else:
                        await event.answer("⚠ Произошла ошибка.", show_alert=True)

            except Exception:
                logger.exception("Error while handling exception")

            return None