"""Tier limit config for the Obsidian vault — Phase 8A."""

from __future__ import annotations

import pytest

from kycai.config.plans import (
    PLANS,
    get_vault_feature,
    get_vault_limit,
    get_vault_revisions_limit,
)


# ── static spec values (ТЗ addendum §3) ───────────────────────────────────────


SPEC = {
    "free": {
        "crud": True,
        "rag": False,
        "max_notes": 50,
        "max_note_size_kb": 64,
        "note_ops_per_day": 100,
    },
    "pro": {
        "crud": True,
        "rag": True,
        "max_notes": 2000,
        "max_note_size_kb": 256,
        "note_ops_per_day": 5000,
    },
    "zeroclaw": {
        "crud": True,
        "rag": True,
        "max_notes": 5000,
        "max_note_size_kb": 512,
        "note_ops_per_day": 20000,
    },
    "enterprise": {
        "crud": True,
        "rag": True,
        "max_notes": -1,
        "max_note_size_kb": -1,
        "note_ops_per_day": -1,
    },
}


@pytest.mark.parametrize("plan", list(SPEC.keys()))
def test_plan_has_vault_section(plan):
    assert "vault" in PLANS[plan]


@pytest.mark.parametrize(
    "plan,feature,expected",
    [
        (plan, feat, val)
        for plan, spec in SPEC.items()
        for feat, val in spec.items()
        if isinstance(val, bool)
    ],
)
def test_vault_feature_values_match_spec(plan, feature, expected):
    assert get_vault_feature(plan, feature) is expected


@pytest.mark.parametrize(
    "plan,limit,expected",
    [
        (plan, lim, val)
        for plan, spec in SPEC.items()
        for lim, val in spec.items()
        if isinstance(val, int) and not isinstance(val, bool)
    ],
)
def test_vault_limit_values_match_spec(plan, limit, expected):
    assert get_vault_limit(plan, limit) == expected


def test_unknown_plan_falls_back_to_free():
    # Unknown tier gets the free plan's limits — NOT enterprise. This matters
    # because misconfigured users must default to the most restrictive, not
    # the most permissive.
    assert get_vault_limit("unknown-plan", "max_notes") == 50
    assert get_vault_feature("unknown-plan", "rag") is False


def test_unknown_feature_returns_false():
    assert get_vault_feature("pro", "teleport") is False


def test_unknown_limit_returns_zero():
    assert get_vault_limit("pro", "light_speed") == 0


# ── Phase 10C: revisions_limit ────────────────────────────────────────────────


@pytest.mark.parametrize(
    "plan,expected",
    [
        ("free", 5),
        ("pro", 50),
        ("zeroclaw", 100),
        ("enterprise", -1),
    ],
)
def test_revisions_limit_matches_phase_10_spec(plan, expected):
    assert get_vault_revisions_limit(plan) == expected


def test_revisions_limit_unknown_plan_falls_back_to_free():
    # Same "most restrictive on misconfig" rule as the other vault limits:
    # an unknown plan gets the free tier's 5-revision cap, not unlimited.
    assert get_vault_revisions_limit("unknown-plan") == 5


def test_revisions_limit_enterprise_is_unlimited_sentinel():
    # Pruner logic uses -1 as the short-circuit signal. Encode that expectation
    # so a future edit can't accidentally set enterprise to a finite cap
    # without a deliberate test change.
    assert get_vault_revisions_limit("enterprise") == -1
