"""Smoke tests for /api/v1/me + /health + /api-keys (Phase 11B Commit 11)."""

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
async def test_me_routes_mounted():
    app = create_app()
    paths = {r.path for r in app.routes if hasattr(r, "path")}
    assert "/api/v1/me" in paths
    assert "/api/v1/me/usage" in paths
    assert "/api/v1/health" in paths
    assert "/api/v1/api-keys" in paths
    assert "/api/v1/api-keys/{key_id}" in paths


@pytest.mark.asyncio
async def test_health_no_auth():
    async with _client() as c:
        r = await c.get("/api/v1/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["version"] == "v1"


@pytest.mark.asyncio
async def test_me_requires_bearer():
    async with _client() as c:
        r = await c.get("/api/v1/me")
    assert r.status_code == 401


@pytest.mark.asyncio
async def test_me_usage_requires_bearer():
    async with _client() as c:
        r = await c.get("/api/v1/me/usage")
    assert r.status_code == 401


@pytest.mark.asyncio
async def test_api_keys_list_requires_bearer():
    async with _client() as c:
        r = await c.get("/api/v1/api-keys")
    assert r.status_code == 401


@pytest.mark.asyncio
async def test_api_keys_create_requires_bearer():
    async with _client() as c:
        r = await c.post("/api/v1/api-keys", json={"name": "test"})
    assert r.status_code == 401


@pytest.mark.asyncio
async def test_api_keys_delete_requires_bearer():
    async with _client() as c:
        r = await c.delete("/api/v1/api-keys/00000000-0000-0000-0000-000000000001")
    assert r.status_code == 401


@pytest.mark.asyncio
async def test_api_keys_create_validation_too_many_scopes():
    async with _client() as c:
        r = await c.post(
            "/api/v1/api-keys",
            json={"name": "t", "scopes": [f"s{i}" for i in range(9)]},
        )
    # 9 scopes > max_length=8 → 422
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_me_models_importable():
    from kycai.api.v1.me import (
        ApiKeyCreate,
        ApiKeyCreatedResponse,
        ApiKeyListItem,
        ApiKeyListResponse,
        ApiKeyRevokedResponse,
        HealthResponse,
        MeResponse,
        UsageResponse,
    )

    from datetime import datetime, timezone
    from uuid import uuid4

    from kycai.api.v1.me import VaultApiLimits, VaultApiUsage

    HealthResponse()
    limits = VaultApiLimits(rpm=60, rpm_burst=10, rpd=1000, tpd=100_000)
    MeResponse(
        user_id=uuid4(),
        telegram_id=123,
        plan="free",
        auth_method="jwt",
        vault_api_limits=limits,
    )
    UsageResponse(
        user_id=uuid4(),
        plan="free",
        vault_api_limits=limits,
        current_usage=VaultApiUsage(rpm=5, rpd=10, tpd=2000),
    )
    ApiKeyCreate(name="k")
    now = datetime.now(timezone.utc)
    ApiKeyCreatedResponse(
        id=uuid4(),
        key="ck_live_abcdef0123456789",
        name="k",
        key_prefix="ck_live_abcd",
        scopes=["vault:read"],
        created_at=now,
        expires_at=None,
    )
    ApiKeyListResponse(keys=[], total=0)
    ApiKeyRevokedResponse(id=uuid4(), revoked_at=now)
