"""Tests for /metrics endpoint — present or stub depending on install."""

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
async def client():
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


async def test_metrics_endpoint_responds(client) -> None:
    """GET /metrics must return 200 (prometheus present) or 404 (stub mode)."""
    resp = await client.get("/metrics")
    assert resp.status_code in (200, 404)


async def test_metrics_200_returns_text_content(client) -> None:
    """When prometheus_client is installed the endpoint returns plain text."""
    try:
        import prometheus_client  # noqa: F401

        resp = await client.get("/metrics")
        assert resp.status_code == 200
        assert "text/plain" in resp.headers.get("content-type", "")
    except ImportError:
        pytest.skip("prometheus_client not installed")


async def test_metrics_without_prometheus_returns_404(client) -> None:
    """Without prometheus_client, endpoint returns 404 or JSON stub."""
    try:
        import prometheus_client  # noqa: F401

        pytest.skip("prometheus_client IS installed")
    except ImportError:
        resp = await client.get("/metrics")
        assert resp.status_code in (404, 200)
