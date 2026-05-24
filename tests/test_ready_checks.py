"""Tests for /health/ready with mocked Postgres + Redis (PR#2).

All tests run without a real database or Redis server.
"""

from __future__ import annotations

import pytest
from httpx import AsyncClient

# ── shape ─────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_ready_response_has_status_field(client: AsyncClient) -> None:
    resp = await client.get("/health/ready")
    assert "status" in resp.json()


@pytest.mark.asyncio
async def test_ready_response_has_checks_field(client: AsyncClient) -> None:
    resp = await client.get("/health/ready")
    body = resp.json()
    assert "checks" in body
    assert "postgres" in body["checks"]
    assert "redis" in body["checks"]


@pytest.mark.asyncio
async def test_ready_checks_have_status_subfield(client: AsyncClient) -> None:
    resp = await client.get("/health/ready")
    checks = resp.json()["checks"]
    assert "status" in checks["postgres"]
    assert "status" in checks["redis"]


# ── all healthy ───────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_ready_all_ok_returns_200(client: AsyncClient) -> None:
    resp = await client.get("/health/ready")
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_ready_all_ok_status_is_ready(client: AsyncClient) -> None:
    resp = await client.get("/health/ready")
    assert resp.json()["status"] == "ready"


@pytest.mark.asyncio
async def test_ready_all_ok_checks_are_ok(client: AsyncClient) -> None:
    checks = (await client.get("/health/ready")).json()["checks"]
    assert checks["postgres"]["status"] == "ok"
    assert checks["redis"]["status"] == "ok"


# ── postgres down ─────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_ready_pg_down_returns_503(client_pg_down: AsyncClient) -> None:
    resp = await client_pg_down.get("/health/ready")
    assert resp.status_code == 503


@pytest.mark.asyncio
async def test_ready_pg_down_status_is_error(client_pg_down: AsyncClient) -> None:
    assert (await client_pg_down.get("/health/ready")).json()["status"] == "error"


@pytest.mark.asyncio
async def test_ready_pg_down_postgres_check_is_error(client_pg_down: AsyncClient) -> None:
    checks = (await client_pg_down.get("/health/ready")).json()["checks"]
    assert checks["postgres"]["status"] == "error"
    assert checks["redis"]["status"] == "ok"


# ── redis down ────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_ready_redis_down_returns_503(client_redis_down: AsyncClient) -> None:
    resp = await client_redis_down.get("/health/ready")
    assert resp.status_code == 503


@pytest.mark.asyncio
async def test_ready_redis_down_status_is_error(client_redis_down: AsyncClient) -> None:
    assert (await client_redis_down.get("/health/ready")).json()["status"] == "error"


@pytest.mark.asyncio
async def test_ready_redis_down_redis_check_is_error(client_redis_down: AsyncClient) -> None:
    checks = (await client_redis_down.get("/health/ready")).json()["checks"]
    assert checks["postgres"]["status"] == "ok"
    assert checks["redis"]["status"] == "error"


# ── both down ─────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_ready_all_down_returns_503(client_all_down: AsyncClient) -> None:
    assert (await client_all_down.get("/health/ready")).status_code == 503


@pytest.mark.asyncio
async def test_ready_all_down_status_is_error(client_all_down: AsyncClient) -> None:
    assert (await client_all_down.get("/health/ready")).json()["status"] == "error"


@pytest.mark.asyncio
async def test_ready_all_down_both_checks_are_error(client_all_down: AsyncClient) -> None:
    checks = (await client_all_down.get("/health/ready")).json()["checks"]
    assert checks["postgres"]["status"] == "error"
    assert checks["redis"]["status"] == "error"


# ── /health is unaffected ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_health_still_ok_when_deps_down(client_all_down: AsyncClient) -> None:
    """/health never depends on external services."""
    resp = await client_all_down.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"
