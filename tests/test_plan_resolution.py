"""Tests for user plan resolution with Redis cache."""

from __future__ import annotations

import pytest

from kycai.db.queries import get_user_plan, invalidate_plan_cache
from tests.fake_redis import FakeRedis


@pytest.fixture()
def redis():
    return FakeRedis()


async def test_get_plan_returns_free_by_default(redis):
    """No DB session and no cache -> default 'free'."""
    plan = await get_user_plan(None, redis, 12345)
    assert plan == "free"


async def test_get_plan_caches_in_redis(redis):
    """After first call, plan is cached in Redis."""
    await get_user_plan(None, redis, 12345)
    cached = await redis.get("plan:12345")
    assert cached == "free"


async def test_get_plan_reads_cache(redis):
    """If cache exists, return cached value without DB."""
    await redis.set("plan:999", "pro")
    plan = await get_user_plan(None, redis, 999)
    assert plan == "pro"


async def test_invalidate_cache(redis):
    await redis.set("plan:123", "pro")
    await invalidate_plan_cache(redis, 123)
    cached = await redis.get("plan:123")
    assert cached is None
