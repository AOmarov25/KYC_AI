"""Tests for ``kycai.integrations.adapter_factory.build_adapter``.

The factory:
  1. Loads the connection row.
  2. If access_token is missing / expired (or within REFRESH_LEEWAY),
     calls the provider's refresh endpoint and persists the new token.
  3. Returns a ready-to-use adapter instance.

We mock both layers — repository as a small in-memory dict, httpx via
MockTransport — so the test stays self-contained.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from kycai.crypto.tokens import generate_key
from kycai.integrations import adapter_factory as af_mod
from kycai.integrations.adapter_factory import (
    ConnectionMissing,
    ConnectionRevoked,
    build_adapter,
)
from kycai.integrations.gdrive import GoogleDriveAdapter
from kycai.integrations.repository import CloudConnection
from kycai.integrations.tokens import (
    decrypt_refresh_token,
    encrypt_refresh_token,
)


class _Settings:
    def __init__(self) -> None:
        self.token_encryption_key = generate_key().decode()
        self.token_encryption_keys = []
        # gdrive credentials slot — required by ProviderConfig.credentials
        self.oauth_gdrive_client_id = "gdrive-client"
        self.oauth_gdrive_client_secret = "gdrive-secret"


# ----------------------------- in-memory repository ------------------------


class _FakeRepoState:
    def __init__(self) -> None:
        self.connection: CloudConnection | None = None
        self.updates: list[dict[str, Any]] = []
        self.status_marks: list[dict[str, Any]] = []
        self.upserts: list[dict[str, Any]] = []


@pytest.fixture()
def settings() -> _Settings:
    return _Settings()


@pytest.fixture()
def state() -> _FakeRepoState:
    return _FakeRepoState()


@pytest.fixture()
def patched(
    monkeypatch: pytest.MonkeyPatch,
    state: _FakeRepoState,
    settings: _Settings,
):
    """Patch repository helpers used by ``adapter_factory``."""
    async def _get_connection(session, *, user_tid, provider):
        return state.connection

    async def _update_access_token(
        session, *, connection_id, access_token_enc, access_expires_at,
    ):
        state.updates.append(
            {
                "id": connection_id,
                "access_token_enc": access_token_enc,
                "access_expires_at": access_expires_at,
            }
        )
        if state.connection is not None:
            state.connection.access_token_enc = access_token_enc
            state.connection.access_expires_at = access_expires_at

    async def _mark_status(session, *, connection_id, status, last_error):
        state.status_marks.append(
            {"id": connection_id, "status": status, "last_error": last_error}
        )
        if state.connection is not None:
            state.connection.status = status

    async def _upsert(session, **kwargs):
        state.upserts.append(kwargs)
        # Pretend the row was rewritten in place — update our stand-in.
        if state.connection is not None:
            state.connection.refresh_token_enc = kwargs["refresh_token_enc"]
            state.connection.access_token_enc = kwargs["access_token_enc"]
            state.connection.access_expires_at = kwargs["access_expires_at"]
            state.connection.scopes = kwargs["scopes"]
        return state.connection

    monkeypatch.setattr(af_mod, "get_connection", _get_connection)
    monkeypatch.setattr(af_mod, "update_access_token", _update_access_token)
    monkeypatch.setattr(af_mod, "mark_connection_status", _mark_status)
    monkeypatch.setattr(
        "kycai.integrations.repository.upsert_connection", _upsert
    )


# Stand-in session that supports commit()
class _Session:
    async def commit(self) -> None: ...


@pytest.fixture()
def session() -> _Session:
    return _Session()


def _mk_connection(
    *,
    settings: _Settings,
    expires_in: int | None,
    refresh_token: str = "rt_original",
    access_token: str | None = "at_cached",
    status: str = "active",
) -> CloudConnection:
    now = datetime.now(UTC)
    expires_at = (
        now + timedelta(seconds=expires_in) if expires_in is not None else None
    )
    return CloudConnection(
        id=uuid.uuid4(),
        user_tid=42,
        provider="gdrive",
        account_id="acc-1",
        account_label="alice@example.com",
        refresh_token_enc=encrypt_refresh_token(
            refresh_token, settings=settings  # type: ignore[arg-type]
        ),
        access_token_enc=(
            encrypt_refresh_token(access_token, settings=settings)  # type: ignore[arg-type]
            if access_token is not None
            else None
        ),
        access_expires_at=expires_at,
        scopes=["scope1"],
        status=status,
        last_error=None,
        created_at=now,
        updated_at=now,
    )


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


# ----------------------------- happy paths ---------------------------------


@pytest.mark.asyncio
async def test_cached_token_used_when_valid(
    settings: _Settings,
    state: _FakeRepoState,
    patched: None,
    session: _Session,
) -> None:
    state.connection = _mk_connection(settings=settings, expires_in=3600)

    refused = httpx.MockTransport(
        lambda req: pytest.fail("refresh must not be called")
    )
    async with httpx.AsyncClient(transport=refused) as client:
        adapter = await build_adapter(
            session,  # type: ignore[arg-type]
            user_tid=42,
            provider="gdrive",
            settings=settings,  # type: ignore[arg-type]
            http_client=client,
        )
    assert isinstance(adapter, GoogleDriveAdapter)
    # Adapter should hold the decrypted cached access_token.
    assert adapter._access_token == "at_cached"  # type: ignore[attr-defined]
    assert state.updates == []  # no persist happened


@pytest.mark.asyncio
async def test_refresh_when_no_cached_access_token(
    settings: _Settings,
    state: _FakeRepoState,
    patched: None,
    session: _Session,
) -> None:
    state.connection = _mk_connection(
        settings=settings, expires_in=None, access_token=None
    )

    def handler(req: httpx.Request) -> httpx.Response:
        # Refresh endpoint
        body = dict(
            item.split("=", 1) for item in req.content.decode().split("&")
        )
        assert body["grant_type"] == "refresh_token"
        assert body["refresh_token"] == "rt_original"
        return httpx.Response(
            200,
            json={
                "access_token": "at_freshly_minted",
                "expires_in": 3600,
                "scope": "scope1",
            },
        )

    async with _client(handler) as client:
        adapter = await build_adapter(
            session,  # type: ignore[arg-type]
            user_tid=42,
            provider="gdrive",
            settings=settings,  # type: ignore[arg-type]
            http_client=client,
        )
    assert adapter._access_token == "at_freshly_minted"  # type: ignore[attr-defined]
    # The factory persisted the new token via update_access_token.
    assert len(state.updates) == 1


@pytest.mark.asyncio
async def test_refresh_when_token_expired(
    settings: _Settings,
    state: _FakeRepoState,
    patched: None,
    session: _Session,
) -> None:
    # Expired 5 minutes ago.
    state.connection = _mk_connection(settings=settings, expires_in=-300)

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "access_token": "at_new",
                "expires_in": 3600,
            },
        )

    async with _client(handler) as client:
        adapter = await build_adapter(
            session,  # type: ignore[arg-type]
            user_tid=42,
            provider="gdrive",
            settings=settings,  # type: ignore[arg-type]
            http_client=client,
        )
    assert adapter._access_token == "at_new"  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_refresh_when_within_leeway(
    settings: _Settings,
    state: _FakeRepoState,
    patched: None,
    session: _Session,
) -> None:
    # Expires in 30 seconds, within 60-second leeway.
    state.connection = _mk_connection(settings=settings, expires_in=30)

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"access_token": "at_proactive", "expires_in": 3600}
        )

    async with _client(handler) as client:
        adapter = await build_adapter(
            session,  # type: ignore[arg-type]
            user_tid=42,
            provider="gdrive",
            settings=settings,  # type: ignore[arg-type]
            http_client=client,
        )
    assert adapter._access_token == "at_proactive"  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_refresh_token_rotation(
    settings: _Settings,
    state: _FakeRepoState,
    patched: None,
    session: _Session,
) -> None:
    """Provider returns a brand-new refresh_token (Dropbox-style
    rotation) — factory must re-encrypt and persist it."""
    state.connection = _mk_connection(settings=settings, expires_in=-1)

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "access_token": "at_n",
                "refresh_token": "rt_rotated",
                "expires_in": 3600,
            },
        )

    async with _client(handler) as client:
        await build_adapter(
            session,  # type: ignore[arg-type]
            user_tid=42,
            provider="gdrive",
            settings=settings,  # type: ignore[arg-type]
            http_client=client,
        )
    # Factory called upsert_connection because refresh_token rotated.
    assert len(state.upserts) == 1
    # Decrypt the new refresh_token_enc → must be "rt_rotated"
    new_refresh = decrypt_refresh_token(
        state.upserts[0]["refresh_token_enc"], settings=settings,  # type: ignore[arg-type]
    )
    assert new_refresh == "rt_rotated"


# ----------------------------- error paths --------------------------------


@pytest.mark.asyncio
async def test_missing_connection_raises(
    settings: _Settings,
    state: _FakeRepoState,
    patched: None,
    session: _Session,
) -> None:
    state.connection = None
    with pytest.raises(ConnectionMissing):
        await build_adapter(
            session,  # type: ignore[arg-type]
            user_tid=42,
            provider="gdrive",
            settings=settings,  # type: ignore[arg-type]
        )


@pytest.mark.asyncio
async def test_revoked_connection_raises(
    settings: _Settings,
    state: _FakeRepoState,
    patched: None,
    session: _Session,
) -> None:
    state.connection = _mk_connection(
        settings=settings, expires_in=3600, status="revoked"
    )
    with pytest.raises(ConnectionRevoked):
        await build_adapter(
            session,  # type: ignore[arg-type]
            user_tid=42,
            provider="gdrive",
            settings=settings,  # type: ignore[arg-type]
        )


@pytest.mark.asyncio
async def test_refresh_failure_flips_status_to_error(
    settings: _Settings,
    state: _FakeRepoState,
    patched: None,
    session: _Session,
) -> None:
    """Provider rejects refresh_token (revoked, scope mismatch, etc.)
    → factory flips connection.status='error' before re-raising."""
    from kycai.integrations.oauth_http import OAuthExchangeError

    state.connection = _mk_connection(settings=settings, expires_in=-1)

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "error": "invalid_grant",
                "error_description": "Token has been revoked.",
            },
        )

    async with _client(handler) as client:
        with pytest.raises(OAuthExchangeError):
            await build_adapter(
                session,  # type: ignore[arg-type]
                user_tid=42,
                provider="gdrive",
                settings=settings,  # type: ignore[arg-type]
                http_client=client,
            )
    assert len(state.status_marks) == 1
    assert state.status_marks[0]["status"] == "error"
