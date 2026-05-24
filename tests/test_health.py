"""Tests for /health and /health/ready endpoints (PR#1)."""

from __future__ import annotations

import pytest
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_health_returns_ok(client: AsyncClient) -> None:
    response = await client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert "version" in data
    assert "uptime_seconds" in data


@pytest.mark.asyncio
async def test_health_ready_returns_ready(client: AsyncClient) -> None:
    response = await client.get("/health/ready")
    assert response.status_code == 200
    assert response.json()["status"] == "ready"


@pytest.mark.asyncio
async def test_health_version(client: AsyncClient) -> None:
    response = await client.get("/health")
    assert response.json()["version"] == "0.1.0"


@pytest.mark.asyncio
async def test_health_uptime_is_non_negative(client: AsyncClient) -> None:
    response = await client.get("/health")
    assert response.json()["uptime_seconds"] >= 0


@pytest.mark.asyncio
async def test_docs_available_in_dev(client: AsyncClient) -> None:
    """OpenAPI docs should be served in development mode."""
    response = await client.get("/docs")
    assert response.status_code == 200


@pytest.mark.asyncio
async def test_health_content_type_json(client: AsyncClient) -> None:
    response = await client.get("/health")
    assert "application/json" in response.headers["content-type"]
