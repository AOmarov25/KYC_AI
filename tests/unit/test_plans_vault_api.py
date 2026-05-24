"""Unit tests for vault_api rate-limit configuration (Phase 11A Commit 1)."""

from __future__ import annotations

from kycai.config.plans import PLANS, get_vault_api_limits


def test_free_vault_api_limits():
    limits = get_vault_api_limits("free")
    assert limits["rpm"] == 60
    assert limits["rpm_burst"] == 10
    assert limits["rpd"] == 1_000
    assert limits["tpd"] == 100_000


def test_pro_vault_api_limits():
    limits = get_vault_api_limits("pro")
    assert limits["rpm"] == 600
    assert limits["rpm_burst"] == 60
    assert limits["rpd"] == 20_000
    assert limits["tpd"] == 2_000_000


def test_zeroclaw_vault_api_limits():
    limits = get_vault_api_limits("zeroclaw")
    assert limits["rpm"] == 6_000
    assert limits["rpm_burst"] == 300
    assert limits["rpd"] == 200_000
    assert limits["tpd"] == 20_000_000


def test_enterprise_vault_api_unlimited():
    limits = get_vault_api_limits("enterprise")
    assert limits["rpm"] is None
    assert limits["rpm_burst"] is None
    assert limits["rpd"] is None
    assert limits["tpd"] is None


def test_unknown_plan_falls_back_to_free():
    unknown = get_vault_api_limits("nope_not_a_plan")
    free = get_vault_api_limits("free")
    assert unknown == free


def test_all_known_plans_expose_vault_api_section():
    for plan_name in PLANS:
        limits = get_vault_api_limits(plan_name)
        assert set(limits.keys()) == {"rpm", "rpm_burst", "rpd", "tpd"}


def test_returned_dict_is_independent_copy():
    """Mutating the returned dict must not contaminate PLANS."""
    limits = get_vault_api_limits("free")
    limits["rpm"] = 999_999
    again = get_vault_api_limits("free")
    assert again["rpm"] == 60
