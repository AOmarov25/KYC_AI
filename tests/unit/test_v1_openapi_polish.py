"""OpenAPI spec polish tests (Phase 11B Commit 12)."""

from __future__ import annotations

import pytest

import socket as _socket_for_pg

def _postgres_reachable() -> bool:
    try:
        _socket_for_pg.getaddrinfo("postgres", 5432)
        return True
    except OSError:
        return False

pytestmark = pytest.mark.skipif(
    not _postgres_reachable(),
    reason="No Postgres DNS — run inside docker compose or with TEST_DATABASE_URL",
)

from kycai.main import create_app


@pytest.fixture
def spec():
    app = create_app()
    return app.openapi()


def test_v1_paths_present(spec):
    v1 = [p for p in spec["paths"] if p.startswith("/api/v1")]
    # Sanity check — we expect the full set from commits 6-11.
    assert len(v1) >= 15


def test_bearer_security_scheme_declared(spec):
    schemes = spec.get("components", {}).get("securitySchemes", {})
    assert "BearerAuth" in schemes
    assert schemes["BearerAuth"]["type"] == "http"
    assert schemes["BearerAuth"]["scheme"] == "bearer"


def test_api_error_schema_declared(spec):
    schemas = spec.get("components", {}).get("schemas", {})
    assert "ApiError" in schemas
    error = schemas["ApiError"]
    # Envelope shape: {"error": {"code", "message", ...}}
    assert error["type"] == "object"
    assert "error" in error["properties"]
    inner = error["properties"]["error"]
    assert "code" in inner["properties"]
    assert "message" in inner["properties"]


def test_v1_operations_carry_bearer_security(spec):
    """Every /api/v1 op other than /health should declare BearerAuth."""
    for path, ops in spec["paths"].items():
        if not path.startswith("/api/v1"):
            continue
        if path == "/api/v1/health":
            continue
        for method, op in ops.items():
            if method not in {"get", "post", "patch", "put", "delete"}:
                continue
            sec = op.get("security", [])
            assert any("BearerAuth" in s for s in sec), (
                f"missing BearerAuth on {method.upper()} {path}"
            )


def test_health_endpoint_no_security(spec):
    """Health is intentionally public — no auth requirement."""
    op = spec["paths"]["/api/v1/health"]["get"]
    # Either security is absent or an empty list (both mean no auth).
    assert not op.get("security")


def test_common_error_responses_attached(spec):
    """Each /api/v1 op must describe 401/403/404/429 with the ApiError schema."""
    covered = 0
    for path, ops in spec["paths"].items():
        if not path.startswith("/api/v1") or path == "/api/v1/health":
            continue
        for method, op in ops.items():
            if method not in {"get", "post", "patch", "put", "delete"}:
                continue
            responses = op.get("responses", {})
            for code in ("401", "403", "404", "429"):
                assert code in responses, (
                    f"{method.upper()} {path} missing response {code}"
                )
                schema_ref = (
                    responses[code]
                    .get("content", {})
                    .get("application/json", {})
                    .get("schema", {})
                    .get("$ref")
                )
                assert schema_ref and schema_ref.endswith("/ApiError"), (
                    f"{method.upper()} {path} response {code} lacks ApiError ref"
                )
            covered += 1
    assert covered >= 15, f"expected ≥15 covered operations, got {covered}"


def test_tag_descriptions_present(spec):
    tags_by_name = {t["name"]: t for t in spec.get("tags", [])}
    for name in (
        "vault-notes",
        "vault-search",
        "vault-folders",
        "vault-links",
        "vault-revisions",
        "vault-me",
    ):
        assert name in tags_by_name, f"tag {name} not described"
        assert tags_by_name[name].get("description")


def test_customise_openapi_is_idempotent():
    """Calling app.openapi() twice returns the cached schema."""
    app = create_app()
    s1 = app.openapi()
    s2 = app.openapi()
    assert s1 is s2  # same cached object
