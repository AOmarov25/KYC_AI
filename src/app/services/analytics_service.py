"""Слой аналитики: DAU/WAU/MAU, статистика пользователей."""
from app.database import db


async def get_activity_counts() -> dict[str, int]:
    """DAU, WAU, MAU по last_active_at."""
    dau = await db.get_dau_count()
    wau = await db.get_wau_count()
    mau = await db.get_mau_count()
    return {"dau": dau, "wau": wau, "mau": mau}


async def get_users_stats():
    """Статистика регистраций и конверсии (прокси к db)."""
    return await db.get_users_stats()
