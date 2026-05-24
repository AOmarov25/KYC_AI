"""Smoke tests for /api/v1/folders + /api/v1/notes/{id}/move (Phase 11B Commit 8)."""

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
async def test_folders_routes_mounted():
    app = create_app()
    paths = {r.path for r in app.routes if hasattr(r, "path")}
    assert "/api/v1/folders" in paths
    assert "/api/v1/notes/{identifier}/move" in paths


@pytest.mark.asyncio
async def test_folders_list_requires_bearer():
    async with _client() as c:
        r = await c.get("/api/v1/folders")
    assert r.status_code == 401


@pytest.mark.asyncio
async def test_move_requires_bearer():
    async with _client() as c:
        r = await c.post(
            "/api/v1/notes/some-slug/move",
            json={"folder": "work"},
        )
    assert r.status_code == 401


@pytest.mark.asyncio
async def test_move_invalid_folder_name_via_pydantic_length():
    """Folder names over 100 chars fail Pydantic validation before auth."""
    async with _client() as c:
        r = await c.post(
            "/api/v1/notes/x/move",
            json={"folder": "a" * 101},
        )
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_move_null_folder_is_valid_payload():
    """Pydantic accepts {"folder": null}; auth then rejects."""
    async with _client() as c:
        r = await c.post(
            "/api/v1/notes/x/move",
            json={"folder": None},
        )
    # Payload is valid → 401 for missing bearer.
    assert r.status_code == 401


@pytest.mark.asyncio
async def test_folder_models_importable():
    from kycai.api.v1.folders import FolderInfo, FoldersResponse, MoveNoteRequest

    fi = FolderInfo(name="work", is_inbox=False, notes_count=5)
    resp = FoldersResponse(folders=[fi], total_folders=1)
    assert resp.total_folders == 1

    mv = MoveNoteRequest(folder="work")
    assert mv.folder == "work"

    mv_null = MoveNoteRequest(folder=None)
    assert mv_null.folder is None


@pytest.mark.asyncio
async def test_folder_name_normalisation_smoke():
    """Ensure the router import path does not re-export FolderError
    normalisation logic — that's intentionally delegated to the
    vault.folders helper. The router passes through."""
    from kycai.vault.folders import FolderError, normalize_folder

    assert normalize_folder(None) is None
    assert normalize_folder("  ") is None
    assert normalize_folder("Work") == "work"

    with pytest.raises(FolderError):
        normalize_folder("-bad-")
