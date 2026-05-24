"""Tests for /health/ready with vLLM as non-critical (degraded) dependency."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from kycai.main import create_app

_PATCH_PG = "kycai.main.check_postgres"
_PATCH_REDIS = "kycai.main.check_redis"
_PATCH_LLM = "kycai.main.LLMClient"
_PATCH_DOCKER = "docker.from_env"


@pytest.fixture
async def client_vllm_down():
    """Client where both PG+Redis are healthy but vLLM is down."""
    app = create_app()
    with (
        patch(_PATCH_PG, new=AsyncMock(return_value=True)),
        patch(_PATCH_REDIS, new=AsyncMock(return_value=True)),
        patch(_PATCH_LLM) as mock_cls,
        patch(_PATCH_DOCKER, return_value=MagicMock()),
    ):
        mock_cls.return_value.health = AsyncMock(return_value={"status": "error"})
        async with (
            app.router.lifespan_context(app),
            AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://testserver",
            ) as c,
        ):
            # Override LLM client after lifespan initialised it
            app.state.llm_client = mock_cls.return_value
            yield c


@pytest.fixture
async def client_vllm_up():
    """Client where PG, Redis and vLLM are all healthy."""
    app = create_app()
    with (
        patch(_PATCH_PG, new=AsyncMock(return_value=True)),
        patch(_PATCH_REDIS, new=AsyncMock(return_value=True)),
        patch(_PATCH_LLM) as mock_cls,
        patch(_PATCH_DOCKER, return_value=MagicMock()),
    ):
        mock_cls.return_value.health = AsyncMock(return_value={"status": "ok"})
        async with (
            app.router.lifespan_context(app),
            AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://testserver",
            ) as c,
        ):
            app.state.llm_client = mock_cls.return_value
            yield c


# ── degraded (vLLM down) ──────────────────────────────────────────────────────


async def test_vllm_down_returns_degraded_status(client_vllm_down) -> None:
    resp = await client_vllm_down.get("/health/ready")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "degraded"


async def test_vllm_down_includes_vllm_check(client_vllm_down) -> None:
    resp = await client_vllm_down.get("/health/ready")
    data = resp.json()
    assert "vllm" in data["checks"]
    assert data["checks"]["vllm"]["status"] == "degraded"


async def test_vllm_down_postgres_redis_still_ok(client_vllm_down) -> None:
    resp = await client_vllm_down.get("/health/ready")
    data = resp.json()
    assert data["checks"]["postgres"]["status"] == "ok"
    assert data["checks"]["redis"]["status"] == "ok"


# ── ready (all healthy) ───────────────────────────────────────────────────────


async def test_all_healthy_returns_ready(client_vllm_up) -> None:
    resp = await client_vllm_up.get("/health/ready")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ready"


async def test_all_healthy_vllm_check_ok(client_vllm_up) -> None:
    resp = await client_vllm_up.get("/health/ready")
    data = resp.json()
    assert data["checks"]["vllm"]["status"] == "ok"
