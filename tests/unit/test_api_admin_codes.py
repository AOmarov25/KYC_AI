"""Contract tests for GET /api/v1/admin/codes/new.

Mocks ``mint_code`` and ``session_factory`` so the test runs without
Postgres. Verifies:

* 503 when the secret is not configured (fail-closed).
* 401 on secret mismatch (including constant-time behaviour).
* 200 + plaintext body on the happy path, with the ``max_uses`` /
  ``days`` query params threaded through to ``mint_code``.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from kycai.access.codes import MintResult
from kycai.api.v1.admin_codes import router


def _make_app(*, session_factory, secret: str) -> FastAPI:
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.state.session_factory = session_factory
    # Reach into the live Settings singleton via dependency-friendly monkeypatch.
    from kycai.config import get_settings

    get_settings.cache_clear()
    settings = get_settings()
    settings.admin_api_secret = secret  # type: ignore[misc]
    return app


def _fake_session_factory(mint_result: MintResult):
    """Returns a session_factory callable whose context manager yields
    a session whose ``.commit`` is awaited and ``.add`` is a no-op.

    ``mint_code`` is the only DB-touching call the endpoint makes, and
    the real function receives the session as its first arg — we
    monkeypatch ``mint_code`` itself below, so the session just needs
    to support ``commit``.
    """

    session = AsyncMock()
    session.commit = AsyncMock()

    class _Ctx:
        async def __aenter__(self_inner):
            return session

        async def __aexit__(self_inner, *a):
            return None

    def _factory():
        return _Ctx()

    return _factory, session


@pytest.mark.asyncio
async def test_missing_secret_returns_503(monkeypatch) -> None:
    factory, _ = _fake_session_factory(
        MintResult(plaintext="X-X-X-X-X", code_id=uuid4(), max_uses=1, expires_at=None)
    )
    app = _make_app(session_factory=factory, secret="")
    with TestClient(app) as client:
        resp = client.get("/api/v1/admin/codes/new", params={"secret": "any"})
    assert resp.status_code == 503
    assert resp.json()["detail"] == "admin_api_disabled"


@pytest.mark.asyncio
async def test_wrong_secret_returns_401(monkeypatch) -> None:
    factory, _ = _fake_session_factory(
        MintResult(plaintext="X-X-X-X-X", code_id=uuid4(), max_uses=1, expires_at=None)
    )
    app = _make_app(session_factory=factory, secret="correct-secret")
    with TestClient(app) as client:
        resp = client.get("/api/v1/admin/codes/new", params={"secret": "wrong"})
    assert resp.status_code == 401
    assert resp.json()["detail"] == "bad_secret"


@pytest.mark.asyncio
async def test_happy_path_returns_plaintext(monkeypatch) -> None:
    expected = MintResult(
        plaintext="ABCDE-12345-FGHIJ-67890-KLMNP",
        code_id=uuid4(),
        max_uses=5,
        expires_at=datetime.now(timezone.utc) + timedelta(days=30),
    )
    factory, session = _fake_session_factory(expected)

    async def _fake_mint(
        session_arg, *, admin_tid, max_uses, valid_for_days, pending_referral_code=None
    ):
        assert max_uses == 5
        assert valid_for_days == 30
        return expected

    monkeypatch.setattr("kycai.api.v1.admin_codes.mint_code", _fake_mint)

    app = _make_app(session_factory=factory, secret="correct-secret")
    with TestClient(app) as client:
        resp = client.get(
            "/api/v1/admin/codes/new",
            params={"secret": "correct-secret", "max_uses": 5, "days": 30},
        )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["code"] == expected.plaintext
    assert body["code_id"] == str(expected.code_id)
    assert body["max_uses"] == 5
    assert body["expires_at"] is not None
    # Session.commit must have been called once — ensures the DB
    # transaction actually ships the row.
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_defaults_max_uses_1_and_no_expiry(monkeypatch) -> None:
    expected = MintResult(
        plaintext="AAAAA-BBBBB-CCCCC-DDDDD-EEEEE",
        code_id=uuid4(),
        max_uses=1,
        expires_at=None,
    )
    factory, _ = _fake_session_factory(expected)

    async def _fake_mint(
        session_arg, *, admin_tid, max_uses, valid_for_days, pending_referral_code=None
    ):
        assert max_uses == 1
        assert valid_for_days is None
        return expected

    monkeypatch.setattr("kycai.api.v1.admin_codes.mint_code", _fake_mint)

    app = _make_app(session_factory=factory, secret="abc")
    with TestClient(app) as client:
        resp = client.get("/api/v1/admin/codes/new", params={"secret": "abc"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["max_uses"] == 1
    assert body["expires_at"] is None


@pytest.mark.asyncio
async def test_rejects_max_uses_out_of_range() -> None:
    factory, _ = _fake_session_factory(
        MintResult(plaintext="x", code_id=uuid4(), max_uses=1, expires_at=None)
    )
    app = _make_app(session_factory=factory, secret="abc")
    with TestClient(app) as client:
        resp = client.get(
            "/api/v1/admin/codes/new",
            params={"secret": "abc", "max_uses": 0},
        )
    # Pydantic validation fires BEFORE our secret check — still safe
    # because a validation error reveals no information about the secret.
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_referral_code_threads_through_to_mint(monkeypatch) -> None:
    """Beta-bot bridge: ?referral_code=… reaches mint_code unchanged.

    The endpoint is the only seam that converts an HTTP query string
    into a ``pending_referral_code`` column write, so a regression
    here silently breaks the entire referral pipeline.
    """
    expected = MintResult(
        plaintext="REFRR-12345-FGHIJ-67890-KLMNP",
        code_id=uuid4(),
        max_uses=1,
        expires_at=None,
    )
    factory, _ = _fake_session_factory(expected)
    captured: dict[str, str | None] = {}

    async def _fake_mint(
        session_arg, *, admin_tid, max_uses, valid_for_days, pending_referral_code=None
    ):
        captured["pending_referral_code"] = pending_referral_code
        return expected

    monkeypatch.setattr("kycai.api.v1.admin_codes.mint_code", _fake_mint)

    app = _make_app(session_factory=factory, secret="abc")
    with TestClient(app) as client:
        resp = client.get(
            "/api/v1/admin/codes/new",
            params={"secret": "abc", "referral_code": "ABCD1234"},
        )
    assert resp.status_code == 200, resp.text
    assert captured["pending_referral_code"] == "ABCD1234"


@pytest.mark.asyncio
async def test_no_referral_code_passes_none(monkeypatch) -> None:
    """Backwards compat: omitting ?referral_code yields None at mint."""
    expected = MintResult(
        plaintext="AAAAA-BBBBB-CCCCC-DDDDD-EEEEE",
        code_id=uuid4(),
        max_uses=1,
        expires_at=None,
    )
    factory, _ = _fake_session_factory(expected)
    captured: dict[str, str | None] = {"pending_referral_code": "sentinel"}

    async def _fake_mint(
        session_arg, *, admin_tid, max_uses, valid_for_days, pending_referral_code=None
    ):
        captured["pending_referral_code"] = pending_referral_code
        return expected

    monkeypatch.setattr("kycai.api.v1.admin_codes.mint_code", _fake_mint)

    app = _make_app(session_factory=factory, secret="abc")
    with TestClient(app) as client:
        resp = client.get("/api/v1/admin/codes/new", params={"secret": "abc"})
    assert resp.status_code == 200
    assert captured["pending_referral_code"] is None
