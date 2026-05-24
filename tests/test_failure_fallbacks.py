from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from kycai.db.queries import get_user_plan, invalidate_plan_cache
from kycai.telegram.middleware import AccessMiddleware, RateLimitMiddleware


class BrokenRedis:
    async def get(self, *_args, **_kwargs):
        raise RuntimeError("redis down")

    async def set(self, *_args, **_kwargs):
        raise RuntimeError("redis down")

    async def delete(self, *_args, **_kwargs):
        raise RuntimeError("redis down")


class BrokenSessionFactory:
    def __call__(self):
        return self

    async def __aenter__(self):
        raise RuntimeError("db down")

    async def __aexit__(self, *_):
        return None


@pytest.mark.asyncio
async def test_get_user_plan_returns_free_when_redis_and_db_fail() -> None:
    plan = await get_user_plan(None, BrokenRedis(), 123)
    assert plan == "free"


@pytest.mark.asyncio
async def test_invalidate_plan_cache_no_raise_on_redis_failure() -> None:
    await invalidate_plan_cache(BrokenRedis(), 123)


@pytest.mark.asyncio
async def test_access_middleware_returns_user_friendly_error_on_db_failure() -> None:
    settings = MagicMock()
    settings.admin_ids_set = set()
    settings.allow_from_set = set()
    settings.dm_policy = "pairing"
    settings.pairing_code_ttl = 3600
    settings.pairing_pending_limit = 5

    mw = AccessMiddleware(settings, BrokenSessionFactory(), BrokenRedis())
    msg = MagicMock()
    msg.from_user = MagicMock()
    msg.from_user.id = 1
    msg.text = "/start"
    msg.answer = AsyncMock()

    handler = AsyncMock()
    await mw(handler, msg, {})
    handler.assert_not_called()
    msg.answer.assert_called_once()


@pytest.mark.asyncio
async def test_rate_limit_middleware_falls_back_when_db_is_down() -> None:
    mw = RateLimitMiddleware(BrokenSessionFactory(), BrokenRedis())

    msg = MagicMock()
    msg.from_user = MagicMock()
    msg.from_user.id = 1
    msg.text = "hello"
    msg.answer = AsyncMock()

    handler = AsyncMock(return_value={"ok": True})
    await mw(handler, msg, {})
    handler.assert_called_once()
