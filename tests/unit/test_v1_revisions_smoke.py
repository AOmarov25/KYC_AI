"""Smoke tests for /api/v1/notes/{id}/revisions + rollback (Phase 11B Commit 10)."""

from __future__ import annotations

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
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c,
        ):
            yield c


@pytest.mark.asyncio
async def test_revision_routes_mounted():
    app = create_app()
    paths = {r.path for r in app.routes if hasattr(r, "path")}
    assert "/api/v1/notes/{identifier}/revisions" in paths
    assert "/api/v1/notes/{identifier}/revisions/{revision_num}" in paths
    assert "/api/v1/notes/{identifier}/rollback/{revision_num}" in paths


@pytest.mark.asyncio
async def test_revisions_endpoints_require_bearer():
    async with _client() as c:
        for url in (
            "/api/v1/notes/x/revisions",
            "/api/v1/notes/x/revisions/1",
        ):
            r = await c.get(url)
            assert r.status_code == 401, url

        r = await c.post("/api/v1/notes/x/rollback/1")
        assert r.status_code == 401


@pytest.mark.asyncio
async def test_revisions_limit_clamped_to_range():
    async with _client() as c:
        r = await c.get("/api/v1/notes/x/revisions?limit=0")
        assert r.status_code == 422
        r = await c.get("/api/v1/notes/x/revisions?limit=1001")
        assert r.status_code == 422


@pytest.mark.asyncio
async def test_revision_num_must_be_int_in_path():
    async with _client() as c:
        r = await c.get("/api/v1/notes/x/revisions/not-a-number")
        assert r.status_code == 422


@pytest.mark.asyncio
async def test_revision_models_importable():
    from kycai.api.v1.revisions import (
        RevisionDetail,
        RevisionSummary,
        RevisionsListResponse,
        RolledBackResponse,
    )

    from datetime import datetime, timezone
    from uuid import uuid4

    nid = uuid4()
    rid = uuid4()
    now = datetime.now(timezone.utc)
    rs = RevisionSummary(
        id=rid, revision_num=3, title="t", folder=None, size_bytes=100, created_at=now
    )
    RevisionsListResponse(
        note_id=nid, current_revision=5, revisions=[rs], total=1
    )
    RevisionDetail(
        id=rid,
        note_id=nid,
        revision_num=3,
        title="t",
        body="hello",
        tags=["a"],
        folder=None,
        size_bytes=100,
        created_at=now,
    )
    RolledBackResponse(
        note_id=nid,
        rollback_from=3,
        new_current_revision=6,
        updated_at=now,
    )
