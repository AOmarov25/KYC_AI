"""Smoke tests for /api/v1/notes/{id}/{backlinks,outgoing} + /api/v1/links/broken."""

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
async def test_link_routes_mounted():
    app = create_app()
    paths = {r.path for r in app.routes if hasattr(r, "path")}
    assert "/api/v1/notes/{identifier}/backlinks" in paths
    assert "/api/v1/notes/{identifier}/outgoing" in paths
    assert "/api/v1/links/broken" in paths


@pytest.mark.asyncio
async def test_all_link_endpoints_require_bearer():
    async with _client() as c:
        for url in (
            "/api/v1/notes/x/backlinks",
            "/api/v1/notes/x/outgoing",
            "/api/v1/links/broken",
        ):
            r = await c.get(url)
            assert r.status_code == 401, url


@pytest.mark.asyncio
async def test_broken_limit_validation():
    """Limit outside [1,500] → 422 before auth."""
    async with _client() as c:
        r = await c.get("/api/v1/links/broken?limit=0")
        assert r.status_code == 422
        r = await c.get("/api/v1/links/broken?limit=1000")
        assert r.status_code == 422


@pytest.mark.asyncio
async def test_broken_limit_valid_then_auth_gate():
    async with _client() as c:
        r = await c.get("/api/v1/links/broken?limit=10")
        assert r.status_code == 401


@pytest.mark.asyncio
async def test_link_models_importable():
    from kycai.api.v1.links import (
        BacklinkNote,
        BacklinksResponse,
        BrokenLink,
        BrokenLinksResponse,
        OutgoingLink,
        OutgoingResponse,
    )

    b = BacklinkNote(id="00000000-0000-0000-0000-000000000001", slug="s", title="t")
    br = BacklinksResponse(note_id=b.id, backlinks=[b], total=1)
    assert br.total == 1

    o = OutgoingLink(
        id=b.id,
        target_slug="x",
        target_note_id=None,
        display_text=None,
        is_broken=True,
    )
    OutgoingResponse(note_id=b.id, outgoing=[o], total=1)

    bl = BrokenLink(
        id=b.id, source_note_id=b.id, target_slug="x", display_text=None
    )
    BrokenLinksResponse(broken=[bl], total=1)
