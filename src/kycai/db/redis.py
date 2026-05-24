"""Async Redis pool initialisation and readiness check.

File is named `redis.py` inside the `kycai.db` package.
The top-level `redis` package (redis-py) is imported via absolute import
and will not shadow this file.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import structlog
from redis.asyncio import Redis
from redis.exceptions import RedisError
from redis.asyncio import from_url as redis_from_url

if TYPE_CHECKING:
    from fastapi import FastAPI

logger = structlog.get_logger(__name__)


async def init_redis(app: FastAPI) -> None:
    """Create Redis connection pool; store on app.state.redis."""
    from kycai.config import get_settings  # lazy — avoids circular import

    url = get_settings().redis_url
    pool: Redis = await redis_from_url(url, encoding="utf-8", decode_responses=True)
    app.state.redis = pool
    logger.debug("redis pool initialised", url=url)


async def close_redis(app: FastAPI) -> None:
    """Close Redis connection pool."""
    pool: Redis | None = getattr(app.state, "redis", None)
    if pool is not None:
        await pool.aclose()
        logger.debug("redis pool closed")


async def check_redis(pool: Redis | None) -> bool:
    """Return True if Redis answers PING, False otherwise."""
    if pool is None:
        return False
    try:
        await pool.ping()
        return True
    except RedisError:
        logger.warning("redis readiness check failed", exc_info=True)
        return False
