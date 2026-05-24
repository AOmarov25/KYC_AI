import asyncio
from app.config import Config
from app.database import db


# ================= ACCESS =================

def is_admin(user_id: int) -> bool:
    return user_id in Config.ADMIN_IDS


def is_moderator(user_id: int) -> bool:
    return user_id in Config.MODERATOR_IDS


def has_access(user_id: int) -> bool:
    return is_admin(user_id) or is_moderator(user_id)


# ================= USER ACTIONS =================

async def grant_premium(admin_id: int, user_id: int, days: int = 30) -> bool:
    """
    Выдаёт premium на N дней. Только админы.
    """

    if not is_admin(admin_id):
        return False

    user = await db.get_user(user_id)
    if not user:
        return False

    success = await db.grant_premium_days(user_id, days)

    if success:
        await db.log_admin_action(admin_id, f"grant_{days}_days", user_id)

    return success


async def ban_user(admin_id: int, user_id: int) -> bool:
    if not is_admin(admin_id):
        return False

    user = await db.get_user(user_id)
    if not user:
        return False

    await db.set_ban(user_id, True)
    await db.log_admin_action(admin_id, "ban", user_id)
    return True


async def unban_user(admin_id: int, user_id: int) -> bool:
    if not is_admin(admin_id):
        return False

    user = await db.get_user(user_id)
    if not user:
        return False

    await db.set_ban(user_id, False)
    await db.log_admin_action(admin_id, "unban", user_id)
    return True


async def add_balance(admin_id: int, user_id: int, amount: float) -> bool:
    """
    Безопасная корректировка баланса через транзакцию.
    """

    if not is_admin(admin_id):
        return False

    if not amount or amount == 0:
        return False

    return await db.adjust_balance_with_log(
        admin_id=admin_id,
        user_id=user_id,
        amount=amount
    )


# ================= BROADCAST =================

async def broadcast(bot, admin_id: int, text: str) -> tuple[int, int]:
    """
    Рассылка только пользователям с включёнными уведомлениями «Рассылки и новости».
    Батчами по 50. Возвращает (sent, failed).
    """

    if not is_admin(admin_id):
        return 0, 0

    if not text or not text.strip():
        return 0, 0

    user_ids = await db.get_user_ids_for_promo_broadcast()
    if not user_ids:
        return 0, 0

    sent = 0
    failed = 0

    async def send(user_id: int):
        nonlocal sent, failed
        try:
            await bot.send_message(user_id, text)
            sent += 1
        except Exception:
            failed += 1

    for i in range(0, len(user_ids), 50):
        batch = user_ids[i:i + 50]
        await asyncio.gather(*(send(uid) for uid in batch))

    await db.log_admin_action(admin_id, "broadcast", None)

    return sent, failed