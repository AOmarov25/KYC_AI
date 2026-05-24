"""Unit tests for the Phase 11A HTTP error adapters."""

from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from kycai.api.auth import AuthError
from kycai.api.error_handlers import (
    auth_exception_handler,
    rate_limit_exception_handler,
    register_api_error_handlers,
)
from kycai.rate_limit.limiter import RateLimitError


def _body(resp: JSONResponse) -> dict:
    return json.loads(resp.body.decode("utf-8"))


# ── rate limit adapter ───────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_rate_limit_structured_returns_429_with_retry_after():
    exc = RateLimitError(
        "rpm exceeded: 61/60",
        limit_type="rpm",
        limit_value=60,
        retry_after=17,
    )
    resp = await rate_limit_exception_handler(request=None, exc=exc)  # type: ignore[arg-type]

    assert resp.status_code == 429
    payload = _body(resp)
    assert payload["error"]["code"] == "rate_limit_exceeded"
    assert payload["error"]["limit_type"] == "rpm"
    assert payload["error"]["limit"] == 60
    assert payload["error"]["retry_after_seconds"] == 17

    assert resp.headers["Retry-After"] == "17"
    assert resp.headers["X-RateLimit-Type"] == "rpm"
    assert resp.headers["X-RateLimit-Limit"] == "60"


@pytest.mark.asyncio
async def test_rate_limit_burst_envelope():
    exc = RateLimitError(
        "burst: 11/10",
        limit_type="burst",
        limit_value=10,
        retry_after=10,
    )
    resp = await rate_limit_exception_handler(request=None, exc=exc)  # type: ignore[arg-type]

    payload = _body(resp)
    assert payload["error"]["limit_type"] == "burst"
    assert resp.headers["X-RateLimit-Type"] == "burst"


@pytest.mark.asyncio
async def test_rate_limit_legacy_form_still_renders_429():
    """A legacy string-only RateLimitError must still produce a 429."""
    exc = RateLimitError("Превышен лимит токенов")
    resp = await rate_limit_exception_handler(request=None, exc=exc)  # type: ignore[arg-type]

    assert resp.status_code == 429
    payload = _body(resp)
    assert payload["error"]["code"] == "rate_limit_exceeded"
    # No structured fields → no Retry-After header.
    assert "Retry-After" not in resp.headers
    assert "limit" not in payload["error"]


# ── auth adapter ─────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_auth_401_sets_www_authenticate():
    exc = AuthError("invalid_api_key", 401)
    resp = await auth_exception_handler(request=None, exc=exc)  # type: ignore[arg-type]

    assert resp.status_code == 401
    payload = _body(resp)
    assert payload["error"]["code"] == "invalid_api_key"
    assert resp.headers["WWW-Authenticate"] == "Bearer"


@pytest.mark.asyncio
async def test_auth_403_omits_www_authenticate():
    exc = AuthError("insufficient_scope", 403)
    resp = await auth_exception_handler(request=None, exc=exc)  # type: ignore[arg-type]

    assert resp.status_code == 403
    assert "WWW-Authenticate" not in resp.headers
    payload = _body(resp)
    assert payload["error"]["code"] == "insufficient_scope"


@pytest.mark.asyncio
async def test_auth_expired_preserves_custom_message():
    exc = AuthError("api_key_expired", 401, message="Your key expired at 2026-04-22")
    resp = await auth_exception_handler(request=None, exc=exc)  # type: ignore[arg-type]

    payload = _body(resp)
    assert payload["error"]["message"] == "Your key expired at 2026-04-22"


# ── registration ─────────────────────────────────────────────────────────────


def test_register_binds_both_handlers():
    app = FastAPI()
    register_api_error_handlers(app)

    # FastAPI stores exception handlers keyed by the exception class.
    assert RateLimitError in app.exception_handlers
    assert AuthError in app.exception_handlers
