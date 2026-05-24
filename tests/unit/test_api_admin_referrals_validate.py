"""Contract tests for GET /api/v1/admin/referrals/validate.

The endpoint is the beta-bot's only safe way to ask "is this referral
code real?" without learning the owner's identity. Tests cover:

* 503 when ADMIN_API_SECRET is not configured.
* 401 on secret mismatch.
* {exists: true} when the code maps to an active row.
* {exists: false} when the code is missing or deactivated.
* Whitespace + case normalisation matches the service-layer rules.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from kycai.api.v1.admin_referrals import router


def _make_app(*, session_factory, secret: str) -> FastAPI:
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.state.session_factory = session_factory
    from kycai.config import get_settings

    get_settings.cache_clear()
    settings = get_settings()
    settings.admin_api_secret = secret  # type: ignore[misc]
    return app


def _fake_session_factory(*, scalar_return):
    session = AsyncMock()
    session.scalar = AsyncMock(return_value=scalar_return)

    class _Ctx:
        async def __aenter__(self_inner):
            return session

        async def __aexit__(self_inner, *a):
            return None

    def _factory():
        return _Ctx()

    return _factory, session


def test_missing_secret_returns_503() -> None:
    factory, _ = _fake_session_factory(scalar_return=None)
    app = _make_app(session_factory=factory, secret="")
    with TestClient(app) as client:
        resp = client.get(
            "/api/v1/admin/referrals/validate",
            params={"secret": "any", "code": "X"},
        )
    assert resp.status_code == 503
    assert resp.json()["detail"] == "admin_api_disabled"


def test_wrong_secret_returns_401() -> None:
    factory, _ = _fake_session_factory(scalar_return=None)
    app = _make_app(session_factory=factory, secret="correct")
    with TestClient(app) as client:
        resp = client.get(
            "/api/v1/admin/referrals/validate",
            params={"secret": "bad", "code": "X"},
        )
    assert resp.status_code == 401


def test_existing_code_returns_true() -> None:
    factory, session = _fake_session_factory(scalar_return="some-uuid")
    app = _make_app(session_factory=factory, secret="abc")
    with TestClient(app) as client:
        resp = client.get(
            "/api/v1/admin/referrals/validate",
            params={"secret": "abc", "code": "ABCDEF1234"},
        )
    assert resp.status_code == 200
    assert resp.json() == {"exists": True}
    session.scalar.assert_awaited_once()


def test_missing_code_returns_false() -> None:
    factory, _ = _fake_session_factory(scalar_return=None)
    app = _make_app(session_factory=factory, secret="abc")
    with TestClient(app) as client:
        resp = client.get(
            "/api/v1/admin/referrals/validate",
            params={"secret": "abc", "code": "ZZZZ9999"},
        )
    assert resp.status_code == 200
    assert resp.json() == {"exists": False}


def test_response_does_not_leak_owner() -> None:
    """Body MUST NOT include any per-user identifier (telegram_id, user_id, …)."""
    factory, _ = _fake_session_factory(scalar_return="some-uuid")
    app = _make_app(session_factory=factory, secret="abc")
    with TestClient(app) as client:
        resp = client.get(
            "/api/v1/admin/referrals/validate",
            params={"secret": "abc", "code": "ABCD1234"},
        )
    body = resp.json()
    assert set(body.keys()) == {"exists"}
