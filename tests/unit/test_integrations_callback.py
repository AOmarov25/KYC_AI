"""End-to-end test for the cloud-integrations OAuth callback router.

Spins up a minimal FastAPI app containing only the
``integrations_oauth`` router and drives it via ``TestClient``.  All
external dependencies (Redis, session factory, the HTTP exchange call,
and the DB upsert) are stubbed at module-import boundaries so the test
stays self-contained and zero-network.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from kycai.integrations import provider_base as _pb_mod
from kycai.integrations.oauth import OAuthFlow
from kycai.integrations.oauth_http import TokenResponse
from tests.fake_redis import FakeRedis


# Patch FakeRedis with getdel once.
async def _fake_getdel(self: FakeRedis, key: str):  # type: ignore[no-untyped-def]
    if self._is_expired(key):  # type: ignore[attr-defined]
        self._data.pop(key, None)  # type: ignore[attr-defined]
        self._expiry.pop(key, None)  # type: ignore[attr-defined]
        return None
    value = self._data.pop(key, None)  # type: ignore[attr-defined]
    self._expiry.pop(key, None)  # type: ignore[attr-defined]
    return value


if not hasattr(FakeRedis, "getdel"):
    FakeRedis.getdel = _fake_getdel  # type: ignore[attr-defined]


# ----------------------------- stubs ---------------------------------------


class _StubSession:
    """Awaits but does nothing — the callback's upsert flow is
    monkeypatched separately."""

    async def commit(self) -> None: ...
    async def __aenter__(self) -> "_StubSession": return self
    async def __aexit__(self, *_: object) -> None: ...


class _StubFactory:
    def __call__(self) -> _StubSession:
        return _StubSession()


class _StubConnection:
    def __init__(self, *, account_label: str | None) -> None:
        self.account_label = account_label
        self.id = "00000000-0000-0000-0000-000000000001"


# ----------------------------- fixtures ------------------------------------


@pytest.fixture()
def redis() -> FakeRedis:
    return FakeRedis()


@pytest.fixture()
def app(monkeypatch: pytest.MonkeyPatch, redis: FakeRedis) -> FastAPI:
    # Feature flag + a token-encryption key so tokens.py works.
    monkeypatch.setenv("CLOUD_INTEGRATIONS_ENABLED", "true")
    monkeypatch.setenv("OAUTH_GDRIVE_CLIENT_ID", "gdrive-client")
    monkeypatch.setenv("OAUTH_GDRIVE_CLIENT_SECRET", "gdrive-secret")
    monkeypatch.setenv("OAUTH_DROPBOX_CLIENT_ID", "dropbox-client")
    monkeypatch.setenv("OAUTH_DROPBOX_CLIENT_SECRET", "dropbox-secret")
    monkeypatch.setenv("TELEGRAM_BOT_USERNAME", "kycaitestbot")

    # Bust the lru_cache on get_settings so the new env vars stick.
    from kycai.config import settings as _settings_mod
    _settings_mod.get_settings.cache_clear()

    # Stub the HTTP token exchange.
    async def _stub_exchange_code(config, *, code, code_verifier=None, **_kwargs):
        if code == "bad-code":
            from kycai.integrations.oauth_http import OAuthExchangeError
            raise OAuthExchangeError("invalid_grant")
        return TokenResponse(
            access_token="at_test",
            refresh_token="rt_test",
            expires_at=datetime.now(UTC) + timedelta(seconds=3600),
            scopes=("scope1",),
            raw={
                "account_id": "acc-1",
                "email": "user@example.com",
            },
        )

    from kycai.api.v1 import integrations_oauth as router_mod
    monkeypatch.setattr(router_mod, "exchange_code", _stub_exchange_code)

    # Stub the DB upsert to avoid needing a real session.
    async def _stub_upsert(session, **kwargs):
        return _StubConnection(account_label=kwargs.get("account_label"))

    monkeypatch.setattr(router_mod, "upsert_connection", _stub_upsert)

    app = FastAPI()
    app.state.session_factory = _StubFactory()
    app.state.redis = redis
    app.include_router(router_mod.router)
    return app


@pytest.fixture()
def client(app: FastAPI) -> TestClient:
    return TestClient(app, raise_server_exceptions=False)


# ----------------------------- happy path ----------------------------------


@pytest.mark.asyncio
async def test_callback_happy_path(
    app: FastAPI, client: TestClient, redis: FakeRedis
) -> None:
    flow = OAuthFlow(redis)
    state = await flow.create_state(user_tid=42, provider="gdrive")

    resp = client.get(
        f"/oauth/v1/callback/gdrive?code=ok&state={state}"
    )
    assert resp.status_code == 200
    html = resp.text
    assert "Connected" in html
    assert "Google Drive" in html
    # Deeplink token was generated and stored in redis under the
    # well-known prefix.
    keys = [k for k in redis._data if k.startswith("oauth:done:")]
    assert len(keys) == 1
    payload = redis._data[keys[0]]
    assert payload.startswith("42|gdrive|")
    assert "user@example.com" in payload


# ----------------------------- validation errors ---------------------------


def test_callback_unknown_provider(client: TestClient) -> None:
    resp = client.get("/oauth/v1/callback/nonexistent?code=x&state=y")
    assert resp.status_code == 200
    assert "Unknown provider" in resp.text


def test_callback_missing_code(client: TestClient) -> None:
    resp = client.get("/oauth/v1/callback/gdrive?state=x")
    assert resp.status_code == 200
    assert "Missing code" in resp.text


def test_callback_missing_state(client: TestClient) -> None:
    resp = client.get("/oauth/v1/callback/gdrive?code=x")
    assert resp.status_code == 200
    assert "Missing code" in resp.text


def test_callback_provider_error_param(client: TestClient) -> None:
    resp = client.get(
        "/oauth/v1/callback/gdrive?error=access_denied&state=x"
    )
    assert resp.status_code == 200
    assert "cancelled or refused" in resp.text


# ----------------------------- state errors --------------------------------


def test_callback_unknown_state(client: TestClient) -> None:
    resp = client.get(
        "/oauth/v1/callback/gdrive?code=x&state=never-issued-state"
    )
    assert resp.status_code == 200
    assert "expired or already used" in resp.text


@pytest.mark.asyncio
async def test_callback_state_replay_rejected(
    app: FastAPI, client: TestClient, redis: FakeRedis
) -> None:
    flow = OAuthFlow(redis)
    state = await flow.create_state(user_tid=1, provider="gdrive")

    # First consume — happy path.
    r1 = client.get(f"/oauth/v1/callback/gdrive?code=ok&state={state}")
    assert r1.status_code == 200
    assert "Connected" in r1.text

    # Second consume with the same state — must be rejected.
    r2 = client.get(f"/oauth/v1/callback/gdrive?code=ok&state={state}")
    assert r2.status_code == 200
    assert "expired or already used" in r2.text


@pytest.mark.asyncio
async def test_callback_provider_mismatch_burns_state(
    app: FastAPI, client: TestClient, redis: FakeRedis
) -> None:
    flow = OAuthFlow(redis)
    # Issue state for gdrive…
    state = await flow.create_state(user_tid=1, provider="gdrive")
    # …but hit callback as if it were dropbox.
    r1 = client.get(f"/oauth/v1/callback/dropbox?code=ok&state={state}")
    assert r1.status_code == 200
    assert "verification failed" in r1.text
    # State must be burned even though provider mismatched.
    r2 = client.get(f"/oauth/v1/callback/gdrive?code=ok&state={state}")
    assert "expired or already used" in r2.text


# ----------------------------- feature flag -------------------------------


def test_callback_disabled_when_flag_off(
    monkeypatch: pytest.MonkeyPatch, redis: FakeRedis
) -> None:
    monkeypatch.setenv("CLOUD_INTEGRATIONS_ENABLED", "false")
    from kycai.config import settings as _settings_mod
    _settings_mod.get_settings.cache_clear()

    from kycai.api.v1 import integrations_oauth as router_mod

    app = FastAPI()
    app.state.session_factory = _StubFactory()
    app.state.redis = redis
    app.include_router(router_mod.router)
    client = TestClient(app, raise_server_exceptions=False)
    resp = client.get("/oauth/v1/callback/gdrive?code=x&state=y")
    assert resp.status_code == 200
    assert "disabled" in resp.text.lower()


# ----------------------------- exchange failure ----------------------------


@pytest.mark.asyncio
async def test_callback_exchange_failure(
    app: FastAPI, client: TestClient, redis: FakeRedis
) -> None:
    flow = OAuthFlow(redis)
    state = await flow.create_state(user_tid=1, provider="gdrive")

    resp = client.get(
        f"/oauth/v1/callback/gdrive?code=bad-code&state={state}"
    )
    assert resp.status_code == 200
    assert "Provider rejected" in resp.text
