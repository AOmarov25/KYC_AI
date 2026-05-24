"""Unit tests for rate limiter using FakeRedis."""

from __future__ import annotations

import pytest

from kycai.rate_limit.limiter import (
    RateLimitError,
    check_request_limit,
    check_token_limit,
    get_usage,
)
from tests.fake_redis import FakeRedis

TID = 9_999_999


@pytest.fixture
def redis() -> FakeRedis:
    return FakeRedis()


# ── RPM limiting ──────────────────────────────────────────────────────────────


async def test_rpm_allows_up_to_limit(redis: FakeRedis) -> None:
    for _ in range(10):
        await check_request_limit(redis, TID, "free")  # must not raise


async def test_rpm_blocks_over_limit(redis: FakeRedis) -> None:
    for _ in range(10):
        await check_request_limit(redis, TID, "free")

    with pytest.raises(RateLimitError, match="лимит"):
        await check_request_limit(redis, TID, "free")


async def test_rpm_pro_has_higher_limit(redis: FakeRedis) -> None:
    for _ in range(60):
        await check_request_limit(redis, TID, "pro")

    with pytest.raises(RateLimitError):
        await check_request_limit(redis, TID, "pro")


async def test_rpm_different_users_independent(redis: FakeRedis) -> None:
    for _ in range(10):
        await check_request_limit(redis, TID, "free")

    # Different TID should still be fine
    await check_request_limit(redis, TID + 1, "free")


# ── TPD token limiting ────────────────────────────────────────────────────────


async def test_tpd_allows_under_limit(redis: FakeRedis) -> None:
    await check_token_limit(redis, TID, "free", tokens=100)
    await check_token_limit(redis, TID, "free", tokens=100)


async def test_tpd_blocks_over_limit(redis: FakeRedis) -> None:
    await check_token_limit(redis, TID, "free", tokens=49_990)
    with pytest.raises(RateLimitError, match="токен"):
        await check_token_limit(redis, TID, "free", tokens=20)


async def test_tpd_different_users_independent(redis: FakeRedis) -> None:
    await check_token_limit(redis, TID, "free", tokens=49_990)
    # Other user still has full allowance
    await check_token_limit(redis, TID + 1, "free", tokens=49_990)


# ── get_usage ─────────────────────────────────────────────────────────────────


async def test_get_usage_returns_counters(redis: FakeRedis) -> None:
    await check_request_limit(redis, TID, "free")
    await check_token_limit(redis, TID, "free", tokens=500)

    usage = await get_usage(redis, TID)
    assert usage["rpm"] == 1
    assert usage["tpd"] == 500
    assert "rpm_ttl" in usage
    assert "tpd_ttl" in usage


async def test_get_usage_zero_when_no_activity(redis: FakeRedis) -> None:
    usage = await get_usage(redis, TID)
    assert usage["rpm"] == 0
    assert usage["tpd"] == 0
