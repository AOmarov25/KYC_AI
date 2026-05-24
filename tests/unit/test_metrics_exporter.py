"""Phase 9C commit 9 — unit tests for the metrics exporter helpers.

The exporter lives outside the `src/kycai` tree (it's a standalone Docker
service with no bot imports). We load it via `importlib.util` so the tests
can exercise its pure helper functions without dragging asyncpg into the
import path for the rest of the suite.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

_EXPORTER_PATH = (
    Path(__file__).resolve().parents[2] / "monitoring" / "metrics-exporter" / "exporter.py"
)


@pytest.fixture(scope="module")
def exporter() -> ModuleType:
    """Load exporter.py as a module from its out-of-tree location."""
    spec = importlib.util.spec_from_file_location("phase9c_exporter", _EXPORTER_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


# ── compute_revenue_estimate ──────────────────────────────────────────────────


def test_revenue_zero_when_everyone_is_free(exporter):
    out = exporter.compute_revenue_estimate({"free": 100, "pro": 0})
    assert out["_total"] == 0.0
    assert out["free"] == 0.0
    assert out["pro"] == 0.0


def test_revenue_multiplies_price_by_count(exporter):
    # Defaults: pro=$20, zeroclaw=$50, enterprise=$500
    out = exporter.compute_revenue_estimate(
        {"free": 10, "pro": 5, "zeroclaw": 2, "enterprise": 1}
    )
    assert out["free"] == 0.0
    assert out["pro"] == 100.0  # 5 × 20
    assert out["zeroclaw"] == 100.0  # 2 × 50
    assert out["enterprise"] == 500.0  # 1 × 500
    assert out["_total"] == 700.0


def test_revenue_accepts_custom_pricing(exporter):
    pricing = {"free": 0.0, "pro": 100.0}
    out = exporter.compute_revenue_estimate({"free": 1, "pro": 3}, pricing=pricing)
    assert out["pro"] == 300.0
    assert out["_total"] == 300.0


def test_revenue_unknown_plan_ignored(exporter):
    # Unknown plan label → price 0, included under the raw key, _total unaffected
    out = exporter.compute_revenue_estimate({"pro": 1, "nonsense": 999})
    assert out["pro"] == 20.0
    assert out["nonsense"] == 0.0
    assert out["_total"] == 20.0


# ── compute_pro_ratio ─────────────────────────────────────────────────────────


def test_pro_ratio_empty(exporter):
    assert exporter.compute_pro_ratio({}) == 0.0


def test_pro_ratio_all_free(exporter):
    assert exporter.compute_pro_ratio({"free": 50}) == 0.0


def test_pro_ratio_mixed(exporter):
    # 5 free + 3 pro + 2 zeroclaw → 5 paid / 10 total = 0.5
    ratio = exporter.compute_pro_ratio({"free": 5, "pro": 3, "zeroclaw": 2})
    assert ratio == 0.5


def test_pro_ratio_all_paid(exporter):
    assert exporter.compute_pro_ratio({"pro": 2, "enterprise": 1}) == 1.0


# ── zero_fill ─────────────────────────────────────────────────────────────────


def test_zero_fill_keeps_existing_values(exporter):
    out = exporter.zero_fill({"free": 10, "pro": 3}, ("free", "pro", "enterprise"))
    assert out == {"free": 10, "pro": 3, "enterprise": 0}


def test_zero_fill_drops_unknown_keys(exporter):
    # Values not in `keys` are excluded — the exporter uses this to stay
    # inside the declared plan label set and avoid high-cardinality drift.
    out = exporter.zero_fill(
        {"free": 1, "ghost": 99}, ("free", "pro")
    )
    assert out == {"free": 1, "pro": 0}


def test_zero_fill_coerces_to_int(exporter):
    # `COUNT(*)::bigint` in Postgres comes back as int; make sure non-int
    # inputs don't blow up the gauge.set() call site downstream.
    out = exporter.zero_fill({"free": "7"}, ("free",))
    assert out == {"free": 7}


# ── _redact ───────────────────────────────────────────────────────────────────


def test_redact_strips_password(exporter):
    url = "postgresql://kycai:hunter2@postgres:5432/kycai"
    assert exporter._redact(url) == "postgresql://kycai:***@postgres:5432/kycai"


def test_redact_passthrough_when_no_password(exporter):
    # No creds → unchanged
    assert exporter._redact("postgresql://postgres/kycai") == "postgresql://postgres/kycai"


def test_redact_passthrough_when_unrecognised(exporter):
    assert exporter._redact("not-a-url") == "not-a-url"


# ── known plans sanity ────────────────────────────────────────────────────────


def test_known_plans_includes_all_pricing_tiers(exporter):
    # Any plan with non-zero pricing must be emitted by zero_fill so panels
    # don't show "No data" when no pro user has signed up yet.
    for plan in exporter.PRICING_USD_MONTHLY:
        assert plan in exporter.KNOWN_PLANS
