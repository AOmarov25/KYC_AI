"""Smoke tests for /api/v1/notes (Phase 11B Commit 6).

End-to-end via ASGITransport against ``create_app()``. Focuses on the
contract surface: routing, auth gating, Pydantic validation, and the
Phase 11A error envelope. Full CRUD happy-path + cross-user isolation
is covered by the Commit 13 integration suite, which stands up a
sqlite session factory + workspace dir.
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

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
from httpx import ASGITransport, AsyncClient

from kycai.main import create_app
from tests.fake_redis import FakeRedis


_PATCH_PG = "kycai.main.check_postgres"
_PATCH_REDIS = "kycai.main.check_redis"
_PATCH_LLM = "kycai.main.LLMClient"
_PATCH_DOCKER = "docker.from_env"
_PATCH_INIT_REDIS = "kycai.main.init_redis"
_PATCH_CLOSE_REDIS = "kycai.main.close_redis"


async def _mock_init_redis(app) -> None:
    app.state.redis = FakeRedis()


async def _mock_close_redis(app) -> None:
    redis = getattr(app.state, "redis", None)
    if redis is not None:
        await redis.aclose()


def _mock_llm_client() -> MagicMock:
    instance = MagicMock()
    instance.health = AsyncMock(return_value={"status": "ok"})
    return MagicMock(return_value=instance)


@asynccontextmanager
async def _client():
    app = create_app()
    with (
        patch(_PATCH_PG, new=AsyncMock(return_value=True)),
        patch(_PATCH_REDIS, new=AsyncMock(return_value=True)),
        patch(_PATCH_INIT_REDIS, new=_mock_init_redis),
        patch(_PATCH_CLOSE_REDIS, new=_mock_close_redis),
        patch(_PATCH_LLM, new=_mock_llm_client()),
        patch(_PATCH_DOCKER, return_value=MagicMock()),
    ):
        async with (
            app.router.lifespan_context(app),
            AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://test",
            ) as c,
        ):
            yield c


# ── routing ──────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_notes_router_mounted_in_openapi():
    app = create_app()
    paths = {r.path for r in app.routes if hasattr(r, "path")}
    assert "/api/v1/notes" in paths
    assert "/api/v1/notes/{identifier}" in paths
    assert "/api/v1/notes/{identifier}/append" in paths


@pytest.mark.asyncio
async def test_openapi_schema_renders_notes_tag():
    app = create_app()
    spec = app.openapi()
    v1_paths = {k for k in spec["paths"] if k.startswith("/api/v1")}
    assert "/api/v1/notes" in v1_paths
    # Operations on /api/v1/notes include GET and POST
    methods = set(spec["paths"]["/api/v1/notes"].keys())
    assert "get" in methods
    assert "post" in methods


# ── auth gating ──────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_list_notes_requires_bearer():
    async with _client() as c:
        r = await c.get("/api/v1/notes")
    assert r.status_code == 401


@pytest.mark.asyncio
async def test_list_notes_rejects_empty_bearer():
    async with _client() as c:
        r = await c.get("/api/v1/notes", headers={"Authorization": "Bearer "})
    assert r.status_code == 401


@pytest.mark.asyncio
async def test_list_notes_rejects_malformed_jwt():
    """Non-ck_live_ bearer falls through to JWT validator → 401."""
    async with _client() as c:
        r = await c.get(
            "/api/v1/notes",
            headers={"Authorization": "Bearer not.a.jwt"},
        )
    assert r.status_code == 401


@pytest.mark.asyncio
async def test_create_empty_payload_returns_422():
    """FastAPI validates the body before the handler runs; empty
    payload → 422 regardless of auth. Request with a valid payload
    shape but no auth header still returns 401 (see next test)."""
    async with _client() as c:
        r = await c.post("/api/v1/notes", json={})
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_create_valid_payload_no_auth_returns_401():
    async with _client() as c:
        r = await c.post("/api/v1/notes", json={"title": "hi"})
    assert r.status_code == 401


# ── Pydantic validation (post-auth) ─────────────────────────────────────────


@pytest.mark.asyncio
async def test_notes_response_models_importable():
    """Smoke: Pydantic models build from a plausible payload."""
    from kycai.api.v1.notes import NoteCreate, NoteUpdate, NoteAppend

    c = NoteCreate(title="t", body="b", tags=["x", "y"], folder=None)
    assert c.title == "t"
    assert c.tags == ["x", "y"]

    u = NoteUpdate(body="new", expected_revision=3)
    assert u.expected_revision == 3

    a = NoteAppend(text="more", expected_revision=2)
    assert a.text == "more"


@pytest.mark.asyncio
async def test_note_create_rejects_empty_title():
    from kycai.api.v1.notes import NoteCreate
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        NoteCreate(title="", body="b")


@pytest.mark.asyncio
async def test_note_create_rejects_too_many_tags():
    from kycai.api.v1.notes import NoteCreate
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        NoteCreate(title="t", tags=[f"t{i}" for i in range(21)])


# ── Phase 11A error adapters still active on /api/v1 ─────────────────────────


@pytest.mark.asyncio
async def test_unauthenticated_response_envelope_via_fastapi_default():
    """Missing bearer surfaces as 401 from the sync JWT path (HTTPException)."""
    async with _client() as c:
        r = await c.get("/api/v1/notes")
    assert r.status_code == 401
    # FastAPI default HTTPException renders {"detail": "..."} — the Phase
    # 11A uniform envelope applies to AuthError (async API-key path) and
    # RateLimitError. This is intentional: the sync JWT validator is
    # unchanged, so old router contracts stay identical.
    body = r.json()
    assert "detail" in body or "error" in body
