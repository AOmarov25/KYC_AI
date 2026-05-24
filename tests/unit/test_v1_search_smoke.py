"""Smoke tests for /api/v1/search (Phase 11B Commit 7)."""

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
async def test_search_route_mounted():
    app = create_app()
    paths = {r.path for r in app.routes if hasattr(r, "path")}
    assert "/api/v1/search" in paths


@pytest.mark.asyncio
async def test_search_requires_bearer():
    async with _client() as c:
        r = await c.get("/api/v1/search?q=hello")
    assert r.status_code == 401


@pytest.mark.asyncio
async def test_search_missing_query_param_is_422():
    """FastAPI requires q; missing → 422 before auth runs."""
    async with _client() as c:
        r = await c.get("/api/v1/search")
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_search_empty_query_with_auth_returns_400():
    """Whitespace-only q must 400 before the DB call — but auth runs first."""
    async with _client() as c:
        r = await c.get(
            "/api/v1/search?q=%20%20",
            headers={"Authorization": "Bearer not.a.jwt"},
        )
    # 401 comes first (JWT path), which is fine — the 400 path is only
    # reachable with valid auth. Empty-query guard is tested at unit
    # level (test_search_empty_query_unit).
    assert r.status_code in (400, 401)


@pytest.mark.asyncio
async def test_search_empty_query_unit():
    """Hit the empty-query guard directly by bypassing auth layering."""
    from fastapi.testclient import TestClient

    from kycai.api.v1.search import search
    from fastapi import FastAPI

    # Standalone app so we don't need to mock Redis/session for this test.
    app = FastAPI()
    app.add_api_route("/search", search, methods=["GET"])
    # The handler calls authorize() which needs app.state — so instead
    # of routing through the endpoint, assert that the body validates
    # the empty-q guard via direct Python invocation. The guard lives
    # at the top of search(), so an empty q raises before any async
    # work happens.
    import pytest as _pytest
    from fastapi import HTTPException

    with _pytest.raises(HTTPException) as exc:
        # ``request`` is unused before the 400 raises.
        await search(request=None, q="   ", top_k=10)  # type: ignore[arg-type]
    assert exc.value.status_code == 400


@pytest.mark.asyncio
async def test_search_response_model_importable():
    from kycai.api.v1.search import SearchItem, SearchResponse

    item = SearchItem(
        note_id="00000000-0000-0000-0000-000000000001",
        slug="t",
        title="T",
        snippet="body",
        score=0.5,
    )
    resp = SearchResponse(query="x", total=1, results=[item])
    assert resp.total == 1


@pytest.mark.asyncio
async def test_snippet_truncation():
    from kycai.api.v1.search import _snippet

    short = "hello world"
    assert _snippet(short) == "hello world"

    long = "x" * 500
    truncated = _snippet(long)
    assert len(truncated) <= 240
    assert truncated.endswith("…")
