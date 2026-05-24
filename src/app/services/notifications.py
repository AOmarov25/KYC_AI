"""Отправка уведомлений пользователям с учётом настроек по типам."""
from aiogram import Bot
from app.database.db import get_user, NOTIFICATION_KEYS


async def send_if_enabled(
    bot: Bot,
    user_id: int,
    text: str,
    kind: str = "balance",
) -> bool:
    """
    Отправляет сообщение пользователю, если включены уведомления данного типа.
    kind: "balance" | "premium" | "promo"
    Возвращает True, если сообщение отправлено, False — если отключены или ошибка.
    """
    user = await get_user(user_id)
    if not user:
        return False
    if user.get("notifications_enabled") is False:
        return False
    if kind not in NOTIFICATION_KEYS:
        kind = "balance"
    if user.get(f"notifications_{kind}") is False:
        return False
    try:
        await bot.send_message(user_id, text)
        return True
    except Exception:
        return False
