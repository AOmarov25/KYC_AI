"""Tests for ZeroClaw REST API endpoints."""

from __future__ import annotations

import pytest

from tests.jwt_utils import make_test_jwt

from kycai.main import create_app
from httpx import ASGITransport, AsyncClient
from tests.fake_redis import FakeRedis
from unittest.mock import AsyncMock, MagicMock, patch

_PATCH_PG = "kycai.main.check_postgres"
_PATCH_REDIS = "kycai.main.check_redis"
_PATCH_LLM = "kycai.main.LLMClient"
_PATCH_DOCKER = "docker.from_env"
_PATCH_INIT_DB = "kycai.main.init_db"
_PATCH_CLOSE_DB = "kycai.main.close_db"
_PATCH_INIT_REDIS = "kycai.main.init_redis"
_PATCH_CLOSE_REDIS = "kycai.main.close_redis"


async def _mock_init_db(app) -> None:
    app.state.engine = None
    app.state.session_factory = None


async def _mock_close_db(app) -> None:
    return None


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


@pytest.fixture
async def zc_client():
    app = create_app()
    with (
        patch(_PATCH_PG, new=AsyncMock(return_value=True)),
        patch(_PATCH_REDIS, new=AsyncMock(return_value=True)),
        patch(_PATCH_INIT_DB, new=_mock_init_db),
        patch(_PATCH_CLOSE_DB, new=_mock_close_db),
        patch(_PATCH_INIT_REDIS, new=_mock_init_redis),
        patch(_PATCH_CLOSE_REDIS, new=_mock_close_redis),
        patch(_PATCH_LLM, new=_mock_llm_client()),
        patch(_PATCH_DOCKER, return_value=MagicMock()),
    ):
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as c,
        ):
            yield c


@pytest.mark.asyncio
async def test_zeroclaw_list_instances(zc_client) -> None:
    resp = await zc_client.get(
        "/api/zeroclaw/my",
        headers={"Authorization": f"Bearer {make_test_jwt(secret='test-jwt-secret', tid=12345)}"},
    )
    assert resp.status_code == 200
    assert isinstance(resp.json(), list)
