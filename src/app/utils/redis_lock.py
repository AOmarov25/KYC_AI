"""Redis lock для критических операций (рассылка и т.д.)."""
from app import redis_client

BROADCAST_LOCK_KEY = "broadcast:lock"
BROADCAST_LOCK_TTL = 86400  # 1 сутки на случай зависания


async def acquire_broadcast_lock(run_id: int) -> bool:
    """Захватить глобальный lock рассылки. Только одна рассылка в момент. Возвращает True если захвачено."""
    if not redis_client.redis:
        return True
    try:
        return await redis_client.redis.set(
            BROADCAST_LOCK_KEY,
            str(run_id),
            nx=True,
            ex=BROADCAST_LOCK_TTL,
        )
    except Exception:
        return False


async def release_broadcast_lock() -> None:
    if not redis_client.redis:
        return
    try:
        await redis_client.redis.delete(BROADCAST_LOCK_KEY)
    except Exception:
        pass


def run_pause_key(run_id: int) -> str:
    return f"broadcast:{run_id}:paused"


def run_stop_key(run_id: int) -> str:
    return f"broadcast:{run_id}:stopped"


async def set_broadcast_paused(run_id: int) -> None:
    if not redis_client.redis:
        return
    try:
        await redis_client.redis.set(run_pause_key(run_id), "1", ex=86400)
    except Exception:
        pass


async def set_broadcast_stopped(run_id: int) -> None:
    if not redis_client.redis:
        return
    try:
        await redis_client.redis.set(run_stop_key(run_id), "1", ex=86400)
    except Exception:
        pass


async def is_broadcast_paused(run_id: int) -> bool:
    if not redis_client.redis:
        return False
    try:
        return await redis_client.redis.get(run_pause_key(run_id)) is not None
    except Exception:
        return False


async def is_broadcast_stopped(run_id: int) -> bool:
    if not redis_client.redis:
        return False
    try:
        return await redis_client.redis.get(run_stop_key(run_id)) is not None
    except Exception:
        return False


async def clear_broadcast_paused(run_id: int) -> None:
    if not redis_client.redis:
        return
    try:
        await redis_client.redis.delete(run_pause_key(run_id))
    except Exception:
        pass
