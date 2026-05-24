"""Shared pytest fixtures.

All fixtures that involve the FastAPI app mock out check_postgres / check_redis
so tests run without real Postgres or Redis.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient
from tests.fake_redis import FakeRedis

# Paths to patch — must match the names imported into kycai.main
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


@pytest.fixture(autouse=True)
def _test_env() -> None:
    """Set mandatory production secrets for app startup in tests."""
    from kycai.crypto.tokens import generate_key

    os.environ["APP_ENV"] = "development"
    os.environ["TOKEN_ENCRYPTION_KEY"] = generate_key().decode("utf-8")
    os.environ["LITELLM_MASTER_KEY"] = "test-master-key"
    os.environ["API_AUTH_MODE"] = "jwt"
    os.environ["API_JWT_SECRET"] = "test-jwt-secret"
    os.environ["API_JWT_ISSUER"] = "kycai-api"
    os.environ["API_JWT_AUDIENCE"] = "kycai-clients"
    os.environ["RAG_EMBEDDER_ALLOW_HASH_FALLBACK"] = "true"
    from kycai.config.settings import get_settings

    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _mock_llm_client() -> MagicMock:
    """Return a mock LLMClient that reports healthy."""
    instance = MagicMock()
    instance.health = AsyncMock(return_value={"status": "ok"})
    mock_cls = MagicMock(return_value=instance)
    return mock_cls


@pytest.fixture()
async def client():
    """Async HTTP client with mocked DB/Redis/LLM/Docker checks (all healthy)."""
    from kycai.main import create_app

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
                base_url="http://testserver",
            ) as c,
        ):
            yield c


@pytest.fixture()
async def client_pg_down():
    """Client where Postgres is unavailable."""
    from kycai.main import create_app

    app = create_app()
    with (
        patch(_PATCH_PG, new=AsyncMock(return_value=False)),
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
                base_url="http://testserver",
            ) as c,
        ):
            yield c


@pytest.fixture()
async def client_redis_down():
    """Client where Redis is unavailable."""
    from kycai.main import create_app

    app = create_app()
    with (
        patch(_PATCH_PG, new=AsyncMock(return_value=True)),
        patch(_PATCH_REDIS, new=AsyncMock(return_value=False)),
        patch(_PATCH_INIT_REDIS, new=_mock_init_redis),
        patch(_PATCH_CLOSE_REDIS, new=_mock_close_redis),
        patch(_PATCH_LLM, new=_mock_llm_client()),
        patch(_PATCH_DOCKER, return_value=MagicMock()),
    ):
        async with (
            app.router.lifespan_context(app),
            AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://testserver",
            ) as c,
        ):
            yield c


@pytest.fixture()
async def client_all_down():
    """Client where both services are unavailable."""
    from kycai.main import create_app

    app = create_app()
    with (
        patch(_PATCH_PG, new=AsyncMock(return_value=False)),
        patch(_PATCH_REDIS, new=AsyncMock(return_value=False)),
        patch(_PATCH_INIT_REDIS, new=_mock_init_redis),
        patch(_PATCH_CLOSE_REDIS, new=_mock_close_redis),
        patch(_PATCH_LLM, new=_mock_llm_client()),
        patch(_PATCH_DOCKER, return_value=MagicMock()),
    ):
        async with (
            app.router.lifespan_context(app),
            AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://testserver",
            ) as c,
        ):
            yield c


@pytest.fixture()
def client_factory():
    """Build ad-hoc app clients with env overrides using shared mocks."""

    @asynccontextmanager
    async def _factory(env_overrides: dict[str, str] | None = None):
        from kycai.config.settings import get_settings
        from kycai.main import create_app

        old: dict[str, str | None] = {}
        for key, value in (env_overrides or {}).items():
            old[key] = os.environ.get(key)
            os.environ[key] = value
        get_settings.cache_clear()
        app = create_app()
        try:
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
                        base_url="http://testserver",
                    ) as c,
                ):
                    yield c
        finally:
            for key, old_value in old.items():
                if old_value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = old_value
            get_settings.cache_clear()

    return _factory
