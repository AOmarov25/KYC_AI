"""Проверка подписки на канал перед доступом к боту."""
import logging
from aiogram import Bot, BaseMiddleware
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.enums import ChatMemberStatus

from app.config import Config
from app.database.db import get_user
from app.ui.i18n import t, normalize_lang

logger = logging.getLogger(__name__)

CACHE_KEY = "channel_sub:"
CACHE_TTL = 3600  # 1 час


class ChannelSubscriptionMiddleware(BaseMiddleware):
    def __init__(self, bot: Bot):
        self.bot = bot

    async def __call__(self, handler, event, data):
        if not Config.CHANNEL_USERNAME:
            return await handler(event, data)

        if not isinstance(event, (Message, CallbackQuery)) or not event.from_user:
            return await handler(event, data)

        user_id = event.from_user.id
        if user_id in Config.ADMIN_IDS:
            return await handler(event, data)

        try:
            user = await get_user(user_id)
        except Exception as e:
            logger.exception("ChannelSubscriptionMiddleware get_user: %s", e)
            return await handler(event, data)

        lang = normalize_lang(user.get("language") if user else None)

        try:
            from app import redis_client
            if redis_client.redis:
                cached = await redis_client.redis.get(f"{CACHE_KEY}{user_id}")
                if cached == b"1":
                    return await handler(event, data)
        except Exception:
            pass

        try:
            chat_id = f"@{Config.CHANNEL_USERNAME}"
            member = await self.bot.get_chat_member(chat_id, user_id)
        except Exception as e:
            logger.warning("get_chat_member failed (channel %s): %s", Config.CHANNEL_USERNAME, e)
            return await handler(event, data)

        if member.status in (ChatMemberStatus.CREATOR, ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.MEMBER):
            try:
                from app import redis_client
                if redis_client.redis:
                    await redis_client.redis.set(f"{CACHE_KEY}{user_id}", "1", ex=CACHE_TTL)
            except Exception:
                pass
            return await handler(event, data)

        text = t(lang, "subscribe_required")
        url = f"https://t.me/{Config.CHANNEL_USERNAME}"
        keyboard = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=t(lang, "subscribe_button"), url=url)],
        ])
        try:
            if isinstance(event, Message):
                await event.answer(text, reply_markup=keyboard)
            else:
                await event.answer(text, show_alert=True)
                if event.message:
                    await event.message.answer(text, reply_markup=keyboard)
        except Exception as e:
            logger.exception("Failed to send subscribe message: %s", e)
        return None
