"""Unit tests for kycai.routing.model_registry (Phase B.3)."""

from __future__ import annotations

import pytest

from kycai.config.plans import (
    TIER_CLOUD_MATRIX,
    cloud_enabled_for_plan,
    get_cloud_budget_caps,
)
from kycai.routing.model_registry import (
    MODEL_REGISTRY,
    ModelProfile,
    TIER_LADDER,
    estimate_turn_cost,
    pick_cloud_aware_model,
    score_model,
    tier_allows,
)


# ── TIER_LADDER sanity ─────────────────────────────────────────────────────


def test_tier_ladder_shape():
    # Phase E.11.1 added ``admin`` as the topmost rung.
    assert TIER_LADDER == ("free", "pro", "zeroclaw", "enterprise", "admin")


def test_tier_allows_reflexive():
    for t in TIER_LADDER:
        assert tier_allows(t, t) is True


def test_tier_allows_higher_passes_lower():
    assert tier_allows("free", "pro") is True
    assert tier_allows("pro", "zeroclaw") is True
    assert tier_allows("zeroclaw", "enterprise") is True
    assert tier_allows("free", "enterprise") is True


def test_tier_allows_lower_blocks_higher():
    assert tier_allows("pro", "free") is False
    assert tier_allows("enterprise", "free") is False
    assert tier_allows("zeroclaw", "pro") is False


def test_tier_allows_unknown_fails_closed():
    # Unknown tier → index 0 (free), so higher requirements block.
    assert tier_allows("pro", "mystery_tier") is False
    # Unknown requirement → index 0 (free), so everyone passes.
    assert tier_allows("mystery_tier", "free") is True


# ── TIER_CLOUD_MATRIX ──────────────────────────────────────────────────────


def test_tier_cloud_matrix_rows_present_for_all_tiers():
    for t in TIER_LADDER:
        assert t in TIER_CLOUD_MATRIX, f"missing tier {t!r}"
        row = TIER_CLOUD_MATRIX[t]
        assert "cloud_enabled" in row
        assert "daily_cap_usd" in row
        assert "monthly_cap_usd" in row


def test_cloud_enabled_free_is_false():
    assert cloud_enabled_for_plan("free") is False


def test_cloud_enabled_paid_tiers_are_true():
    for t in ("pro", "zeroclaw", "enterprise"):
        assert cloud_enabled_for_plan(t) is True, f"{t} should allow cloud"


def test_cloud_enabled_unknown_defaults_to_free():
    assert cloud_enabled_for_plan("mystery") is False


def test_get_cloud_budget_caps_monotonic():
    """Higher tiers must have budgets ≥ lower tiers (monotonic)."""
    prev_daily = prev_monthly = -1.0
    for t in TIER_LADDER:
        d, m = get_cloud_budget_caps(t)
        assert d >= prev_daily, f"{t} daily cap regressed"
        assert m >= prev_monthly, f"{t} monthly cap regressed"
        prev_daily, prev_monthly = d, m


# ── MODEL_REGISTRY shape ────────────────────────────────────────────────────


def test_registry_has_local_and_cloud_profiles():
    providers = {p.provider for p in MODEL_REGISTRY}
    assert "local" in providers
    assert "openrouter" in providers


def test_registry_local_profiles_zero_cost():
    for p in MODEL_REGISTRY:
        if not p.is_cloud():
            assert p.cost_per_mtok_in == 0.0
            assert p.cost_per_mtok_out == 0.0


def test_registry_cloud_profiles_have_nonzero_cost_or_are_free_labelled():
    """Cloud profiles either charge or carry an ``or-free*`` alias.
    Phase E.6 added several free-tier OpenRouter mirrors (or-free-chat,
    or-free-reason, or-free-coder, or-free-bigchat) — accept any
    ``or-free*`` prefix instead of the original singular ``or-free``."""
    for p in MODEL_REGISTRY:
        if p.is_cloud() and not p.alias.startswith("or-free"):
            assert p.cost_per_mtok_out > 0


def test_registry_categories_are_valid():
    valid = {"chat", "reasoning", "code", "embedding"}
    for p in MODEL_REGISTRY:
        assert p.category in valid


def test_registry_requires_tier_are_valid():
    for p in MODEL_REGISTRY:
        assert p.requires_tier in TIER_LADDER


# ── estimate_turn_cost ─────────────────────────────────────────────────────


def test_estimate_turn_cost_zero_for_local():
    local = next(p for p in MODEL_REGISTRY if p.provider == "local")
    assert estimate_turn_cost(local) == 0.0


def test_estimate_turn_cost_matches_hand_calc():
    sonnet = next(p for p in MODEL_REGISTRY if p.alias == "or-sonnet-4")
    # 500 in + 500 out at $3/mtok in + $15/mtok out =
    # (500 * 3 + 500 * 15) / 1_000_000 = 0.009
    assert estimate_turn_cost(sonnet, prompt_tokens=500, completion_tokens=500) == pytest.approx(0.009, rel=1e-6)


# ── score_model ────────────────────────────────────────────────────────────


def test_score_model_wrong_category_zero():
    p = next(p for p in MODEL_REGISTRY if p.alias == "kus-chat")
    assert (
        score_model(
            p,
            category="reasoning",
            user_tier="enterprise",
            budget_remaining_usd=100.0,
        )
        == 0
    )


def test_score_model_tier_gate_blocks_free():
    sonnet = next(p for p in MODEL_REGISTRY if p.alias == "or-sonnet-4")
    # or-sonnet-4 requires zeroclaw. Free user gets 0.
    assert (
        score_model(
            sonnet,
            category="reasoning",
            user_tier="free",
            budget_remaining_usd=100.0,
        )
        == 0
    )


def test_score_model_budget_exhaustion_zero():
    sonnet = next(p for p in MODEL_REGISTRY if p.alias == "or-sonnet-4")
    # $0.001 won't cover ~$0.009 estimated turn cost.
    assert (
        score_model(
            sonnet,
            category="reasoning",
            user_tier="enterprise",
            budget_remaining_usd=0.001,
        )
        == 0
    )


def test_score_model_local_gets_bonus():
    local = next(p for p in MODEL_REGISTRY if p.alias == "kus-reasoning")
    cloud = next(p for p in MODEL_REGISTRY if p.alias == "or-deepseek")
    s_local = score_model(
        local,
        category="reasoning",
        user_tier="enterprise",
        budget_remaining_usd=100.0,
    )
    s_cloud = score_model(
        cloud,
        category="reasoning",
        user_tier="enterprise",
        budget_remaining_usd=100.0,
    )
    # Local should still win for reasoning category even though the
    # cloud quality score is +2 (78 vs 80): local gets +15 bonus.
    assert s_local > s_cloud


def test_score_model_slow_latency_penalty():
    kus_reasoning = next(p for p in MODEL_REGISTRY if p.alias == "kus-reasoning")
    # kus-reasoning has p50 8000ms which triggers the -5 slow penalty.
    s = score_model(
        kus_reasoning,
        category="reasoning",
        user_tier="enterprise",
        budget_remaining_usd=100.0,
    )
    # Quality 78 + 15 local bonus - 5 slow = 88.
    assert s == 88


# ── pick_cloud_aware_model ────────────────────────────────────────────────


def test_pick_for_free_user_returns_local_only():
    pick = pick_cloud_aware_model(
        category="chat",
        user_tier="free",
        budget_remaining_usd=100.0,
    )
    assert pick is not None
    assert pick.provider == "local"


def test_pick_for_enterprise_reasoning_with_budget_picks_cloud():
    """With unlimited budget, the cost-aware scorer picks the highest-
    scoring cloud reasoning profile. With Phase E.13 ``factor=2.0``
    cost penalty in effect, ``or-gpt5`` (q=92, $1.25/Mtok in =>
    score 90) edges out ``or-sonnet-4`` (q=92, $3/Mtok in => score
    86) and ``kus-reasoning`` (78+15-5 = 88). Paying enterprise users
    with room in the cap get the better cloud model."""
    pick = pick_cloud_aware_model(
        category="reasoning",
        user_tier="enterprise",
        budget_remaining_usd=100.0,
    )
    assert pick is not None
    assert pick.alias == "or-gpt5"


def test_pick_for_pro_reasoning_stays_local_when_budget_tight():
    """or-sonnet-4 requires zeroclaw — pro tier can't touch it.
    or-deepseek (80) vs kus-reasoning (88 after bonuses) → local wins."""
    pick = pick_cloud_aware_model(
        category="reasoning",
        user_tier="pro",
        budget_remaining_usd=0.20,  # pro daily cap
    )
    assert pick is not None
    assert pick.alias == "kus-reasoning"


def test_pick_budget_zero_forces_local():
    """$0 remaining → all cloud models score 0 → pick must be local."""
    pick = pick_cloud_aware_model(
        category="reasoning",
        user_tier="enterprise",
        budget_remaining_usd=0.0,
    )
    assert pick is not None
    assert pick.provider == "local"


def test_pick_no_category_match_returns_none():
    pick = pick_cloud_aware_model(
        category="nonexistent_category",
        user_tier="enterprise",
        budget_remaining_usd=100.0,
    )
    assert pick is None


def test_pick_code_category_free_tier_blocked():
    """kus-coder requires pro; no other code profile exists → free
    user has no code model → returns None."""
    pick = pick_cloud_aware_model(
        category="code",
        user_tier="free",
        budget_remaining_usd=100.0,
    )
    assert pick is None


# ── integration with the hook ────────────────────────────────────────────


def test_hook_respects_cloud_routing_disabled(monkeypatch):
    """With CLOUD_ROUTING_ENABLED=false the hook must not consult the
    cloud scorer; cloud_chosen in the metadata must stay None."""
    monkeypatch.delenv("CLOUD_ROUTING_ENABLED", raising=False)
    monkeypatch.setenv("ROUTER_ADMIN_TIDS", "42")
    from kycai.routing.auto_router_hook import AutoRouterHook

    hook = AutoRouterHook()
    assert hook._cloud_routing_enabled is False


def test_hook_flag_on(monkeypatch):
    monkeypatch.setenv("CLOUD_ROUTING_ENABLED", "true")
    from kycai.routing.auto_router_hook import AutoRouterHook

    hook = AutoRouterHook()
    assert hook._cloud_routing_enabled is True
