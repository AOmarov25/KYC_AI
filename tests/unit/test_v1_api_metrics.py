"""Phase 11 /api/v1 metrics tests (Commit 14)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kycai.observability.api_v1_metrics import (
    endpoint_group,
    observe_api_v1_request,
    observe_rate_limit_hit,
    observe_tokens_consumed,
    set_active_api_keys,
)


# ── endpoint_group mapping ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    "path,expected",
    [
        ("/api/v1/notes", "notes"),
        ("/api/v1/notes/abc123", "notes"),
        ("/api/v1/notes/abc/revisions", "notes"),
        ("/api/v1/notes/abc/revisions/3", "notes"),
        ("/api/v1/notes/abc/rollback/2", "notes"),
        ("/api/v1/search", "search"),
        ("/api/v1/folders", "folders"),
        ("/api/v1/links/broken", "links"),
        ("/api/v1/revisions", "revisions"),
        ("/api/v1/me", "me"),
        ("/api/v1/me/usage", "me"),
        ("/api/v1/api-keys", "api-keys"),
        ("/api/v1/api-keys/abc", "api-keys"),
        ("/api/v1/health", "health"),
        ("/api/referrals/me", "other"),
        ("/api/v1/", "root"),
    ],
)
def test_endpoint_group_mapping(path: str, expected: str):
    assert endpoint_group(path) == expected


# ── observer helpers are idempotent + don't blow up ─────────────────────────


def test_observers_accept_multiple_calls():
    # These are no-ops if prometheus_client is missing; when present
    # they must accept repeated invocations without raising.
    observe_api_v1_request(
        path="/api/v1/notes",
        method="GET",
        status=200,
        auth_method="jwt",
        latency_seconds=0.02,
    )
    observe_api_v1_request(
        path="/api/v1/search",
        method="GET",
        status=429,
        auth_method="api_key",
        latency_seconds=0.005,
    )
    observe_rate_limit_hit(limit_type="rpm", tier="free")
    observe_rate_limit_hit(limit_type="burst", tier="pro")
    observe_tokens_consumed(path="/api/v1/search", tier="pro", tokens=500)
    observe_tokens_consumed(path="/api/v1/search", tier="pro", tokens=0)  # ignored
    set_active_api_keys(tier="free", value=3)
    set_active_api_keys(tier="pro", value=12)


def test_observe_tokens_ignores_non_positive():
    # Zero and negative should short-circuit silently.
    observe_tokens_consumed(path="/api/v1/search", tier="free", tokens=0)
    observe_tokens_consumed(path="/api/v1/search", tier="free", tokens=-10)


# ── Grafana dashboard JSON ──────────────────────────────────────────────────


def test_grafana_dashboard_json_exists_and_parses():
    path = Path("/opt/kyc/grafana/dashboards/phase-11-api.json")
    assert path.exists(), "Phase 11 dashboard JSON missing"
    spec = json.loads(path.read_text())
    assert spec["uid"] == "phase-11-api"
    assert "Phase 11 Public API" in spec["title"]
    assert "kycai" in spec["tags"]
    assert "phase-11" in spec["tags"]


def test_grafana_dashboard_has_key_panels():
    path = Path("/opt/kyc/grafana/dashboards/phase-11-api.json")
    spec = json.loads(path.read_text())
    panel_titles = [p["title"] for p in spec["panels"]]
    # Representative panels from each section
    for expected in (
        "Requests (5m)",
        "Error rate (5m)",
        "Rate-limit hits (5m)",
        "Tokens consumed (1h)",
        "P50 / P95 / P99 latency (all endpoints)",
        "Active API keys per tier",
    ):
        assert expected in panel_titles, (
            f"missing panel {expected!r} in phase-11-api dashboard"
        )


def test_grafana_panels_reference_v1_metrics():
    """All non-row panels must reference at least one kycai_api_v1_*
    metric so the dashboard stays tightly coupled to the Phase 11
    surface. If a panel sneaks in without that prefix it's probably
    leftover from a copy-paste from another dashboard."""
    path = Path("/opt/kyc/grafana/dashboards/phase-11-api.json")
    spec = json.loads(path.read_text())
    checked = 0
    for panel in spec["panels"]:
        if panel["type"] == "row":
            continue
        joined = " ".join(t.get("expr", "") for t in panel.get("targets", []))
        assert "kycai_api_v1_" in joined, (
            f"panel {panel['title']!r} has no v1 metric in targets"
        )
        checked += 1
    assert checked >= 10, f"expected at least 10 non-row panels, got {checked}"


# ── Prometheus alert rules ──────────────────────────────────────────────────


def test_alert_rules_file_exists_and_has_three_rules():
    import yaml

    path = Path("/opt/kyc/prometheus/rules/phase_11_api.yml")
    assert path.exists()
    data = yaml.safe_load(path.read_text())
    rules = data["groups"][0]["rules"]
    names = [r["alert"] for r in rules]
    assert "ApiV1HighErrorRate" in names
    assert "ApiV1RateLimitSurge" in names
    assert "ApiV1AuthFailureSurge" in names


def test_alert_expressions_reference_v1_metrics():
    import yaml

    path = Path("/opt/kyc/prometheus/rules/phase_11_api.yml")
    data = yaml.safe_load(path.read_text())
    for rule in data["groups"][0]["rules"]:
        assert "kycai_api_v1_" in rule["expr"], (
            f"alert {rule['alert']} does not reference a v1 metric"
        )
