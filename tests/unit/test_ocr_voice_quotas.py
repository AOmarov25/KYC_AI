"""Phase G.2 — per-tier OCR + voice daily quota tests.

Pin the contract added in `TOOLS_QUOTA_MATRIX`:
  free       — ocr=10/d   voice=5/d
  pro        — ocr=200/d  voice=100/d
  zeroclaw   — ocr=1000/d voice=500/d
  enterprise — ocr=-1     voice=-1   (unlimited)
  admin      — ocr=-1     voice=-1
"""

from __future__ import annotations

import pytest

from kycai.config.plans import TOOLS_QUOTA_MATRIX, get_tool_quota
from kycai.security.quotas import (
    ToolQuotaError,
    check_tool_quota,
    get_tool_usage,
    increment_tool_usage,
    peek_tool_quota,
)
from tests.fake_redis import FakeRedis


TID = 4242424


@pytest.fixture
def redis() -> FakeRedis:
    return FakeRedis()


# ── matrix shape ────────────────────────────────────────────────────────


def test_matrix_has_ocr_voice_for_every_tier():
    for tier in ("free", "pro", "zeroclaw", "enterprise", "admin"):
        row = TOOLS_QUOTA_MATRIX[tier]
        assert "ocr" in row, f"{tier} missing ocr quota"
        assert "voice" in row, f"{tier} missing voice quota"


def test_get_tool_quota_resolves_ocr_voice():
    assert get_tool_quota("free", "ocr") == 10
    assert get_tool_quota("free", "voice") == 5
    assert get_tool_quota("pro", "ocr") == 200
    assert get_tool_quota("pro", "voice") == 100
    assert get_tool_quota("zeroclaw", "ocr") == 1000
    assert get_tool_quota("zeroclaw", "voice") == 500
    assert get_tool_quota("enterprise", "ocr") == -1
    assert get_tool_quota("admin", "voice") == -1


def test_rate_limit_tier_resolves_to_plan_for_ocr_voice():
    """``api_100`` rate-limit-tier resolves to ``enterprise`` plan
    via _RATE_TIER_TO_PLAN_TIER (plans.py:251). ``chat_50`` → ``pro``."""
    assert get_tool_quota("api_100", "ocr") == -1
    assert get_tool_quota("chat_50", "voice") == 100


# ── enforcement ─────────────────────────────────────────────────────────


async def test_free_user_ocr_blocks_after_10(redis):
    for _ in range(10):
        await check_tool_quota(redis, TID, "ocr", plan="free")
    with pytest.raises(ToolQuotaError, match="Превышен"):
        await check_tool_quota(redis, TID, "ocr", plan="free")


async def test_free_user_voice_blocks_after_5(redis):
    for _ in range(5):
        await check_tool_quota(redis, TID, "voice", plan="free")
    with pytest.raises(ToolQuotaError):
        await check_tool_quota(redis, TID, "voice", plan="free")


async def test_pro_ocr_cap_200(redis):
    """Burn 100 — must NOT block (pro cap is 200)."""
    for _ in range(100):
        await check_tool_quota(redis, TID, "ocr", plan="pro")


async def test_enterprise_ocr_unlimited_no_redis_writes(redis):
    """Unlimited tier short-circuits before any Redis write."""
    for _ in range(50):
        await check_tool_quota(redis, TID, "ocr", plan="enterprise")
    u = await get_tool_usage(redis, TID)
    assert u["search"] == 0  # not touched
    # ``ocr`` doesn't appear in get_tool_usage because that helper
    # only reports search/fetch/admin (Phase 5.3 surface). Use direct
    # increment_tool_usage check:
    n = await increment_tool_usage(redis, TID, "ocr", plan="enterprise")
    assert n == -1  # unlimited sentinel


async def test_admin_voice_unlimited(redis):
    for _ in range(100):
        await check_tool_quota(redis, TID, "voice", plan="admin")
    n = await increment_tool_usage(redis, TID, "voice", plan="admin")
    assert n == -1


async def test_peek_unlimited_does_not_increment_for_voice(redis):
    await peek_tool_quota(redis, TID, "voice", plan="enterprise")
    raw = await redis.get(f"quota:voice:{TID}")
    assert raw is None or raw == ""


async def test_metered_tier_increments_redis(redis):
    n = await increment_tool_usage(redis, TID, "ocr", plan="pro")
    assert n == 1
    raw = await redis.get(f"quota:ocr:{TID}")
    if isinstance(raw, bytes):
        raw = raw.decode()
    assert raw == "1"


async def test_unknown_plan_falls_back_to_free_ocr(redis):
    for _ in range(10):
        await check_tool_quota(redis, TID, "ocr", plan="mystery")
    with pytest.raises(ToolQuotaError):
        await check_tool_quota(redis, TID, "ocr", plan="mystery")
