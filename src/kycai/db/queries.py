"""Database query helpers for user data."""

from __future__ import annotations

from typing import Any

_PLAN_CACHE_TTL: int = 300  # 5 minutes


async def get_user_plan(
    session: Any | None,
    redis: Any,
    telegram_id: int,
) -> str:
    """Return the plan name for *telegram_id*. Checks Redis cache first.

    Fallback policy:
    - Redis errors are ignored (degraded cache path).
    - DB errors return best-effort default "free".
    """
    cache_key = f"plan:{telegram_id}"

    # 1. Check cache (best effort)
    try:
        cached = await redis.get(cache_key)
        if cached is not None:
            return cached if isinstance(cached, str) else cached.decode()
    except Exception:
        cached = None

    # 2. Query DB if session available
    plan = "free"
    if session is not None:
        try:
            import sqlalchemy as sa

            from kycai.db.models import User

            result = await session.execute(
                sa.select(User.plan).where(User.telegram_id == telegram_id)
            )
            row = result.scalar_one_or_none()
            if row is not None:
                plan = str(row)
        except Exception:
            return plan

    # 3. Cache result (best effort)
    try:
        await redis.set(cache_key, plan, ex=_PLAN_CACHE_TTL)
    except Exception:
        pass
    return plan


async def invalidate_plan_cache(redis: Any, telegram_id: int) -> None:
    """Remove cached plan for *telegram_id*."""
    try:
        await redis.delete(f"plan:{telegram_id}")
    except Exception:
        pass
