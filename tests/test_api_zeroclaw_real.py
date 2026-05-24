"""Integration tests for ZeroClaw REST API with real service wiring."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from tests.jwt_utils import make_test_jwt
from httpx import ASGITransport, AsyncClient

from kycai.main import create_app
from tests.fake_redis import FakeRedis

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
def mock_docker():
    with patch(_PATCH_DOCKER) as mock:
        client = MagicMock()
        mock.return_value = client

        # Container mock
        container = MagicMock()
        container.id = "abc123full"
        container.short_id = "abc123"
        container.status = "running"
        container.name = "zeroclaw-12345"
        client.containers.run.return_value = container
        client.containers.get.return_value = container
        client.containers.list.return_value = [container]
        yield client


@pytest.fixture
async def zc_client(mock_docker):
    """Async HTTP client with mocked DB/Redis/LLM/Docker (all healthy)."""
    app = create_app()
    with (
        patch(_PATCH_PG, new=AsyncMock(return_value=True)),
        patch(_PATCH_REDIS, new=AsyncMock(return_value=True)),
        patch(_PATCH_INIT_DB, new=_mock_init_db),
        patch(_PATCH_CLOSE_DB, new=_mock_close_db),
        patch(_PATCH_INIT_REDIS, new=_mock_init_redis),
        patch(_PATCH_CLOSE_REDIS, new=_mock_close_redis),
        patch(_PATCH_LLM, new=_mock_llm_client()),
    ):
        async with (
            app.router.lifespan_context(app),
            AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://testserver",
            ) as c,
        ):
            yield c


# ── Tests ─────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_stop_instance_returns_status(zc_client):
    resp = await zc_client.post(
        "/api/zeroclaw/abc123/stop",
        headers={"Authorization": f"Bearer {make_test_jwt(secret='test-jwt-secret', tid=12345)}"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "stopped"
    assert data["instance_id"] == "abc123"


@pytest.mark.asyncio
async def test_start_instance_returns_status(zc_client):
    resp = await zc_client.post(
        "/api/zeroclaw/abc123/start",
        headers={"Authorization": f"Bearer {make_test_jwt(secret='test-jwt-secret', tid=12345)}"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "started"
    assert data["instance_id"] == "abc123"


@pytest.mark.asyncio
async def test_delete_instance_returns_status(zc_client):
    resp = await zc_client.delete(
        "/api/zeroclaw/abc123",
        headers={"Authorization": f"Bearer {make_test_jwt(secret='test-jwt-secret', tid=12345)}"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "deleted"
    assert data["instance_id"] == "abc123"


@pytest.mark.asyncio
async def test_list_my_instances(zc_client):
    resp = await zc_client.get(
        "/api/zeroclaw/my",
        headers={"Authorization": f"Bearer {make_test_jwt(secret='test-jwt-secret', tid=12345)}"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert isinstance(data, list)
    assert len(data) == 1
    assert data[0]["container_id"] == "abc123"
    assert data[0]["status"] == "running"


@pytest.mark.asyncio
async def test_stop_nonexistent_returns_not_found(mock_docker):
    """When Docker raises NotFound, the endpoint returns HTTP 404."""
    import docker.errors

    mock_docker.containers.get.side_effect = docker.errors.NotFound("gone")

    app = create_app()
    with (
        patch(_PATCH_PG, new=AsyncMock(return_value=True)),
        patch(_PATCH_REDIS, new=AsyncMock(return_value=True)),
        patch(_PATCH_INIT_DB, new=_mock_init_db),
        patch(_PATCH_CLOSE_DB, new=_mock_close_db),
        patch(_PATCH_INIT_REDIS, new=_mock_init_redis),
        patch(_PATCH_CLOSE_REDIS, new=_mock_close_redis),
        patch(_PATCH_LLM, new=_mock_llm_client()),
    ):
        async with (
            app.router.lifespan_context(app),
            AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://testserver",
            ) as c,
        ):
            resp = await c.post(
                "/api/zeroclaw/nonexistent/stop",
                headers={
                    "Authorization": f"Bearer {make_test_jwt(secret='test-jwt-secret', tid=12345)}"
                },
            )
            assert resp.status_code == 404
            data = resp.json()
            assert data["detail"] == "instance not found"
