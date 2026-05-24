"""Tests for Redis caching in is_approved (PR#3)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from kycai.access.allowlist import is_approved
from kycai.db.models import AccessStatus, UserAccess
from tests.fake_redis import FakeRedis


def _session_returning(record) -> AsyncMock:
    session = AsyncMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = record
    session.execute = AsyncMock(return_value=result)
    return session


# ── cache hit: approved ───────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_is_approved_returns_true_on_approved_cache() -> None:
    redis = FakeRedis()
    await redis.set("access:status:1111", "approved", ex=300)
    session = AsyncMock()

    assert await is_approved(session, redis, tid=1111) is True


@pytest.mark.asyncio
async def test_is_approved_does_not_query_db_on_cache_hit() -> None:
    redis = FakeRedis()
    await redis.set("access:status:2222", "approved", ex=300)
    session = AsyncMock()

    await is_approved(session, redis, tid=2222)
    session.execute.assert_not_called()


# ── cache hit: not approved ───────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_is_approved_returns_false_on_pending_cache() -> None:
    redis = FakeRedis()
    await redis.set("access:status:3333", "pending", ex=300)
    session = AsyncMock()

    assert await is_approved(session, redis, tid=3333) is False


@pytest.mark.asyncio
async def test_is_approved_returns_false_on_denied_cache() -> None:
    redis = FakeRedis()
    await redis.set("access:status:4444", "denied", ex=300)
    session = AsyncMock()

    assert await is_approved(session, redis, tid=4444) is False


# ── cache miss: queries DB ────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_is_approved_queries_db_on_cache_miss() -> None:
    redis = FakeRedis()
    session = _session_returning(None)

    await is_approved(session, redis, tid=5555)
    session.execute.assert_called_once()


@pytest.mark.asyncio
async def test_is_approved_returns_false_when_no_db_record() -> None:
    redis = FakeRedis()
    session = _session_returning(None)

    assert await is_approved(session, redis, tid=6666) is False


@pytest.mark.asyncio
async def test_is_approved_returns_true_for_approved_db_record() -> None:
    redis = FakeRedis()
    record = MagicMock(spec=UserAccess)
    record.status = AccessStatus.approved
    session = _session_returning(record)

    assert await is_approved(session, redis, tid=7777) is True


@pytest.mark.asyncio
async def test_is_approved_returns_false_for_pending_db_record() -> None:
    redis = FakeRedis()
    record = MagicMock(spec=UserAccess)
    record.status = AccessStatus.pending
    session = _session_returning(record)

    assert await is_approved(session, redis, tid=8888) is False


# ── cache population ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_is_approved_populates_cache_after_db_miss() -> None:
    redis = FakeRedis()
    session = _session_returning(None)

    await is_approved(session, redis, tid=9001)
    cached = await redis.get("access:status:9001")
    assert cached is not None


@pytest.mark.asyncio
async def test_is_approved_caches_approved_status() -> None:
    redis = FakeRedis()
    record = MagicMock(spec=UserAccess)
    record.status = AccessStatus.approved
    session = _session_returning(record)

    await is_approved(session, redis, tid=9002)
    assert await redis.get("access:status:9002") == "approved"


@pytest.mark.asyncio
async def test_is_approved_second_call_uses_cache() -> None:
    """After first DB query, second call must not hit DB again."""
    redis = FakeRedis()
    session = _session_returning(None)

    await is_approved(session, redis, tid=9003)
    await is_approved(session, redis, tid=9003)
    assert session.execute.call_count == 1  # only one DB query total
