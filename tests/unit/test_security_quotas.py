"""Unit tests for kycai.security.quotas using the in-tree FakeRedis.

Phase E.18 — quotas now route through ``TOOLS_QUOTA_MATRIX`` keyed on the
caller's plan. The legacy plan-less calls fall back to FREE-tier env-var
caps; new ``plan=`` kwarg paths exercise the per-tier matrix.
"""

from __future__ import annotations

import pytest

from kycai.security.quotas import (
    ToolQuotaError,
    check_tool_quota,
    get_tool_usage,
    increment_tool_usage,
    peek_tool_quota,
)
from tests.fake_redis import FakeRedis

TID = 7_654_321

# Phase E.18 free-tier defaults (also the env-var fallback caps).
_FREE_SEARCH = 50
_FREE_FETCH = 75


@pytest.fixture
def redis() -> FakeRedis:
    return FakeRedis()


# ── plan-less (free-tier fallback) ─────────────────────────────────────────


async def test_search_allows_up_to_limit(redis: FakeRedis) -> None:
    for _ in range(_FREE_SEARCH):
        await check_tool_quota(redis, TID, "search")


async def test_search_blocks_over_limit(redis: FakeRedis) -> None:
    for _ in range(_FREE_SEARCH):
        await check_tool_quota(redis, TID, "search")
    with pytest.raises(ToolQuotaError, match="Превышен"):
        await check_tool_quota(redis, TID, "search")


async def test_fetch_has_own_limit(redis: FakeRedis) -> None:
    for _ in range(_FREE_FETCH):
        await check_tool_quota(redis, TID, "fetch")
    with pytest.raises(ToolQuotaError):
        await check_tool_quota(redis, TID, "fetch")


async def test_different_users_have_independent_quotas(redis: FakeRedis) -> None:
    for _ in range(_FREE_SEARCH):
        await check_tool_quota(redis, TID, "search")
    # Another user unaffected
    await check_tool_quota(redis, TID + 1, "search")


async def test_per_tool_quotas_are_independent(redis: FakeRedis) -> None:
    for _ in range(_FREE_SEARCH):
        await check_tool_quota(redis, TID, "search")
    # search exhausted but fetch quota is fresh
    await check_tool_quota(redis, TID, "fetch")


async def test_cost_parameter_applies(redis: FakeRedis) -> None:
    await check_tool_quota(redis, TID, "search", cost=40)
    await check_tool_quota(redis, TID, "search", cost=10)  # total = 50 = _FREE_SEARCH
    with pytest.raises(ToolQuotaError):
        await check_tool_quota(redis, TID, "search", cost=1)


async def test_get_tool_usage_returns_counters(redis: FakeRedis) -> None:
    await check_tool_quota(redis, TID, "search")
    await check_tool_quota(redis, TID, "search")
    await check_tool_quota(redis, TID, "fetch")
    u = await get_tool_usage(redis, TID)
    assert u["search"] == 2
    assert u["fetch"] == 1
    assert u["admin"] == 0


async def test_disabled_tool_always_blocks(redis: FakeRedis, monkeypatch) -> None:
    from kycai.security import quotas as q

    # Phase E.18 — _limit_for now takes (tool, plan=None); patch to ignore both.
    monkeypatch.setattr(q, "_limit_for", lambda _tool, plan=None: 0)
    with pytest.raises(ToolQuotaError, match="отключён"):
        await check_tool_quota(redis, TID, "search")


async def test_unknown_tool_raises_value_error(redis: FakeRedis) -> None:
    with pytest.raises(ValueError):
        await check_tool_quota(redis, TID, "bogus")  # type: ignore[arg-type]


# ── Phase E.18 — per-tier matrix ──────────────────────────────────────────


async def test_enterprise_tier_is_unlimited_search(redis: FakeRedis) -> None:
    """Enterprise tier has search=-1 (unlimited) — fires far past the
    free-tier cap without raising."""
    for _ in range(_FREE_SEARCH * 3):  # 150 calls — way over free cap
        await check_tool_quota(redis, TID, "search", plan="enterprise")


async def test_admin_tier_is_unlimited_fetch(redis: FakeRedis) -> None:
    """Admin tier has fetch=-1; mirror enterprise behaviour."""
    for _ in range(_FREE_FETCH * 3):
        await check_tool_quota(redis, TID, "fetch", plan="admin")


async def test_pro_tier_search_cap_is_500(redis: FakeRedis) -> None:
    """Pro plan-ladder name resolves directly to TOOLS_QUOTA_MATRIX['pro']
    where search=500. Free user (50 cap) can't reach this."""
    # Burn 100 calls — would block free, must not block pro.
    for _ in range(100):
        await check_tool_quota(redis, TID, "search", plan="pro")


async def test_chat_50_rate_limit_tier_resolves_to_pro(redis: FakeRedis) -> None:
    """``chat_50`` (rate-limit-tier name) resolves through
    _RATE_TIER_TO_PLAN_TIER → ``pro`` → cap 500."""
    for _ in range(100):
        await check_tool_quota(redis, TID, "search", plan="chat_50")


async def test_api_100_rate_limit_tier_resolves_to_enterprise(
    redis: FakeRedis,
) -> None:
    """``api_100`` resolves to ``enterprise`` → unlimited."""
    for _ in range(_FREE_SEARCH * 3):
        await check_tool_quota(redis, TID, "search", plan="api_100")


async def test_unknown_plan_collapses_to_free(redis: FakeRedis) -> None:
    """Unknown plan name falls back to the free row (50 search cap)."""
    for _ in range(_FREE_SEARCH):
        await check_tool_quota(redis, TID, "search", plan="mystery_tier")
    with pytest.raises(ToolQuotaError):
        await check_tool_quota(redis, TID, "search", plan="mystery_tier")


async def test_peek_unlimited_does_not_increment(redis: FakeRedis) -> None:
    """Unlimited tiers must NOT increment the Redis counter — this lets
    enterprise users avoid burning DB writes on a counter no one reads."""
    await peek_tool_quota(redis, TID, "search", plan="enterprise")
    await peek_tool_quota(redis, TID, "search", plan="enterprise")
    u = await get_tool_usage(redis, TID)
    assert u["search"] == 0


async def test_increment_unlimited_returns_minus_one(redis: FakeRedis) -> None:
    """Unlimited tiers' ``increment_tool_usage`` returns -1 sentinel and
    skips the Redis write."""
    n = await increment_tool_usage(redis, TID, "search", plan="enterprise")
    assert n == -1
    u = await get_tool_usage(redis, TID)
    assert u["search"] == 0


async def test_increment_metered_tier_writes_counter(redis: FakeRedis) -> None:
    """Pro tier IS metered (cap 500); increment must hit Redis."""
    n = await increment_tool_usage(redis, TID, "search", plan="pro")
    assert n == 1
    u = await get_tool_usage(redis, TID)
    assert u["search"] == 1
