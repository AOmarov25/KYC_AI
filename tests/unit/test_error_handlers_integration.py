"""End-to-end ASGI test that the error handlers activate on a live FastAPI."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from kycai.api.auth import AuthError
from kycai.api.error_handlers import register_api_error_handlers
from kycai.rate_limit.limiter import RateLimitError


def _build_app() -> FastAPI:
    app = FastAPI()
    register_api_error_handlers(app)

    @app.get("/boom_rpm")
    async def boom_rpm() -> None:
        raise RateLimitError(
            "rpm: 61/60",
            limit_type="rpm",
            limit_value=60,
            retry_after=42,
        )

    @app.get("/boom_legacy")
    async def boom_legacy() -> None:
        raise RateLimitError("плохо")

    @app.get("/boom_auth")
    async def boom_auth() -> None:
        raise AuthError("invalid_api_key", 401)

    @app.get("/boom_scope")
    async def boom_scope() -> None:
        raise AuthError("insufficient_scope", 403)

    return app


@pytest.mark.asyncio
async def test_rate_limit_propagates_to_429():
    app = _build_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/boom_rpm")
    assert r.status_code == 429
    body = r.json()
    assert body["error"]["code"] == "rate_limit_exceeded"
    assert body["error"]["limit"] == 60
    assert body["error"]["retry_after_seconds"] == 42
    assert r.headers["retry-after"] == "42"
    assert r.headers["x-ratelimit-type"] == "rpm"
    assert r.headers["x-ratelimit-limit"] == "60"


@pytest.mark.asyncio
async def test_legacy_rate_limit_error_still_serialises():
    app = _build_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/boom_legacy")
    assert r.status_code == 429
    assert r.json()["error"]["code"] == "rate_limit_exceeded"
    assert "retry-after" not in r.headers


@pytest.mark.asyncio
async def test_auth_error_401_with_www_authenticate():
    app = _build_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/boom_auth")
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == "Bearer"
    assert r.json()["error"]["code"] == "invalid_api_key"


@pytest.mark.asyncio
async def test_auth_error_403_without_www_authenticate():
    app = _build_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/boom_scope")
    assert r.status_code == 403
    assert "www-authenticate" not in r.headers
    assert r.json()["error"]["code"] == "insufficient_scope"
