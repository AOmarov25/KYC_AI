"""Unit tests for the Phase 11A vault_api rate-limit helpers."""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from kycai.rate_limit.limiter import (
    RateLimitError,
    check_vault_api_request_limit,
    consume_vault_api_tokens,
    get_vault_api_usage,
    subject_id_from_auth,
)
from tests.fake_redis import FakeRedis


# A fixed "now" simplifies bucket-boundary reasoning in these tests.
# Aligned to a day-boundary so rpd walk-forward tests don't cross midnight.
FIXED_NOW = 1_699_920_000  # day bucket 19675, second-of-day = 0


# ── subject_id_from_auth ────────────────────────────────────────────────────


@dataclass
class _AuthStub:
    auth_method: str
    user_tid: int
    api_key_id: object | None


def test_subject_id_from_jwt_ctx():
    ctx = _AuthStub(auth_method="jwt", user_tid=42, api_key_id=None)
    assert subject_id_from_auth(ctx) == ("tid", "42")


def test_subject_id_from_api_key_ctx():
    ctx = _AuthStub(auth_method="api_key", user_tid=42, api_key_id="abc-123")
    assert subject_id_from_auth(ctx) == ("key", "abc-123")


def test_subject_id_api_key_without_id_falls_back_to_tid():
    ctx = _AuthStub(auth_method="api_key", user_tid=99, api_key_id=None)
    assert subject_id_from_auth(ctx) == ("tid", "99")


# ── check_vault_api_request_limit ───────────────────────────────────────────


@pytest.mark.asyncio
async def test_enterprise_plan_bypasses_request_limits():
    redis = FakeRedis()
    # An enterprise subject should fly through thousands of requests.
    for _ in range(100):
        await check_vault_api_request_limit(
            redis, "tid:99", "tid", "enterprise", now=FIXED_NOW
        )


@pytest.mark.asyncio
async def test_free_tier_rpm_raises_with_retry_after():
    redis = FakeRedis()
    # free tier: rpm=60
    for i in range(60):
        await check_vault_api_request_limit(
            redis, "u1", "tid", "free", burst_guard=False, now=FIXED_NOW
        )
    with pytest.raises(RateLimitError) as exc:
        await check_vault_api_request_limit(
            redis, "u1", "tid", "free", burst_guard=False, now=FIXED_NOW
        )
    assert exc.value.limit_type == "rpm"
    assert exc.value.limit_value == 60
    assert exc.value.retry_after is not None
    assert 1 <= exc.value.retry_after <= 60


@pytest.mark.asyncio
async def test_free_tier_rpd_raises_after_rpm_absorbed():
    redis = FakeRedis()
    # free tier: rpd=1000. Drive rpm to just under the minute cap so we
    # can cross the day cap on a different minute bucket.
    # To exercise rpd without hitting rpm we walk the clock forward by
    # 60s each request — fresh rpm bucket, same rpd bucket. FIXED_NOW is
    # aligned to day-boundary so 1000 * 60s = 60k < 86_400s stays in-day.
    for i in range(1000):
        await check_vault_api_request_limit(
            redis, "uD", "tid", "free", burst_guard=False, now=FIXED_NOW + i * 60
        )
    with pytest.raises(RateLimitError) as exc:
        await check_vault_api_request_limit(
            redis, "uD", "tid", "free", burst_guard=False, now=FIXED_NOW + 1000 * 60
        )
    assert exc.value.limit_type == "rpd"
    assert exc.value.limit_value == 1000


@pytest.mark.asyncio
async def test_subject_type_separation_between_tid_and_key():
    """A JWT and an API-key subject must never share a counter."""
    redis = FakeRedis()
    # Burn 60 rpm for the tid subject.
    for _ in range(60):
        await check_vault_api_request_limit(
            redis, "shared", "tid", "free", burst_guard=False, now=FIXED_NOW
        )
    with pytest.raises(RateLimitError):
        await check_vault_api_request_limit(
            redis, "shared", "tid", "free", burst_guard=False, now=FIXED_NOW
        )
    # The same id under the "key" namespace must still have a fresh bucket.
    await check_vault_api_request_limit(
        redis, "shared", "key", "free", burst_guard=False, now=FIXED_NOW
    )


@pytest.mark.asyncio
async def test_burst_guard_trips_at_limit_plus_one():
    redis = FakeRedis()
    # free tier: rpm_burst=10
    for _ in range(10):
        await check_vault_api_request_limit(
            redis, "burst", "tid", "free", now=FIXED_NOW
        )
    with pytest.raises(RateLimitError) as exc:
        await check_vault_api_request_limit(
            redis, "burst", "tid", "free", now=FIXED_NOW
        )
    assert exc.value.limit_type == "burst"
    assert exc.value.limit_value == 10
    assert exc.value.retry_after == 10


@pytest.mark.asyncio
async def test_burst_guard_can_be_disabled():
    redis = FakeRedis()
    # Without burst guard, 10 rapid requests must pass (rpm=60 for free).
    for _ in range(10):
        await check_vault_api_request_limit(
            redis, "ng", "tid", "free", burst_guard=False, now=FIXED_NOW
        )


# ── consume_vault_api_tokens ────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_consume_tokens_under_limit():
    redis = FakeRedis()
    await consume_vault_api_tokens(
        redis, "u", "tid", "free", tokens=500, now=FIXED_NOW
    )
    usage = await get_vault_api_usage(redis, "u", "tid", now=FIXED_NOW)
    assert usage["tpd"] == 500


@pytest.mark.asyncio
async def test_consume_tokens_raises_when_exceeded():
    redis = FakeRedis()
    # free tier tpd = 100_000. Consume in two chunks to exhaust it.
    await consume_vault_api_tokens(
        redis, "u", "tid", "free", tokens=99_000, now=FIXED_NOW
    )
    with pytest.raises(RateLimitError) as exc:
        await consume_vault_api_tokens(
            redis, "u", "tid", "free", tokens=2_000, now=FIXED_NOW
        )
    assert exc.value.limit_type == "tpd"
    assert exc.value.limit_value == 100_000


@pytest.mark.asyncio
async def test_consume_tokens_enterprise_no_cap():
    redis = FakeRedis()
    await consume_vault_api_tokens(
        redis, "u", "tid", "enterprise", tokens=50_000_000, now=FIXED_NOW
    )


@pytest.mark.asyncio
async def test_consume_tokens_ignores_non_positive():
    redis = FakeRedis()
    await consume_vault_api_tokens(
        redis, "u", "tid", "free", tokens=0, now=FIXED_NOW
    )
    await consume_vault_api_tokens(
        redis, "u", "tid", "free", tokens=-10, now=FIXED_NOW
    )
    usage = await get_vault_api_usage(redis, "u", "tid", now=FIXED_NOW)
    assert usage["tpd"] == 0


# ── get_vault_api_usage ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_usage_snapshot_zero_by_default():
    redis = FakeRedis()
    usage = await get_vault_api_usage(redis, "u", "tid", now=FIXED_NOW)
    assert usage == {"rpm": 0, "rpd": 0, "tpd": 0}


@pytest.mark.asyncio
async def test_usage_reflects_request_consumption():
    redis = FakeRedis()
    for _ in range(5):
        await check_vault_api_request_limit(
            redis, "u", "tid", "free", burst_guard=False, now=FIXED_NOW
        )
    usage = await get_vault_api_usage(redis, "u", "tid", now=FIXED_NOW)
    assert usage["rpm"] == 5
    assert usage["rpd"] == 5


# ── RateLimitError backwards-compat + structured form ───────────────────────


def test_rate_limit_error_legacy_form_still_works():
    """Telegram callers pass a string; no new kwargs → None structured fields."""
    err = RateLimitError("Превышен лимит: 60/10 rpm")
    assert "Превышен" in str(err)
    assert err.limit_type is None
    assert err.limit_value is None
    assert err.retry_after is None


def test_rate_limit_error_structured_form():
    err = RateLimitError(
        "too many requests",
        limit_type="rpm",
        limit_value=60,
        retry_after=13,
    )
    assert err.limit_type == "rpm"
    assert err.limit_value == 60
    assert err.retry_after == 13
