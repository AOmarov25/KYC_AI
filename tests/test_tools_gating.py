"""Tests for plan-gated tool access."""

from __future__ import annotations

import pytest

from kycai.tools import FeatureNotAvailableError, check_feature

# ── free plan restrictions ────────────────────────────────────────────────────


def test_voice_blocked_for_free_plan() -> None:
    with pytest.raises(FeatureNotAvailableError, match="voice"):
        check_feature("free", "voice")


def test_sandbox_blocked_for_free_plan() -> None:
    with pytest.raises(FeatureNotAvailableError, match="sandbox"):
        check_feature("free", "sandbox")


def test_coder_blocked_for_free_plan() -> None:
    with pytest.raises(FeatureNotAvailableError, match="can_use_coder"):
        check_feature("free", "can_use_coder")


# ── pro plan permissions ──────────────────────────────────────────────────────


def test_voice_allowed_for_pro_plan() -> None:
    check_feature("pro", "voice")  # must not raise


def test_sandbox_allowed_for_pro_plan() -> None:
    check_feature("pro", "sandbox")  # must not raise


def test_coder_allowed_for_pro_plan() -> None:
    check_feature("pro", "can_use_coder")  # must not raise


# ── unknown feature ───────────────────────────────────────────────────────────


def test_unknown_feature_raises() -> None:
    with pytest.raises(FeatureNotAvailableError):
        check_feature("pro", "nonexistent_feature")


# ── unknown plan falls back to free ──────────────────────────────────────────


def test_unknown_plan_treated_as_free() -> None:
    with pytest.raises(FeatureNotAvailableError):
        check_feature("enterprise_9000", "sandbox")
