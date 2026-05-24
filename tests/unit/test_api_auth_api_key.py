"""Unit tests for the async API-key auth path (Phase 11A Commit 3)."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from kycai.api.api_keys import generate_api_key
from kycai.api.auth import (
    AuthError,
    authenticate_api_key,
    require_api_auth_async,
)
from kycai.db.models import User, UserApiKey, UserPlan, UserRole


def _make_user() -> User:
    return User(
        id=uuid.uuid4(),
        telegram_id=424242,
        role=UserRole.user,
        plan=UserPlan.free,
    )


def _make_key(
    user: User,
    full_key: str | None = None,
    scopes: list[str] | None = None,
    revoked: bool = False,
    expires_in: timedelta | None = None,
) -> tuple[UserApiKey, str]:
    if full_key is None:
        full_key, prefix, digest = generate_api_key()
    else:
        from kycai.api.api_keys import KEY_DISPLAY_PREFIX_LENGTH, hash_api_key

        prefix = full_key[:KEY_DISPLAY_PREFIX_LENGTH]
        digest = hash_api_key(full_key)

    now = datetime.now(timezone.utc)
    key = UserApiKey(
        id=uuid.uuid4(),
        user_id=user.id,
        name="test",
        key_prefix=prefix,
        key_hash=digest,
        scopes=scopes or ["vault:read", "vault:write"],
        created_at=now,
        expires_at=(now + expires_in) if expires_in else None,
        revoked_at=now if revoked else None,
    )
    return key, full_key


def _session_returning(row_tuple: tuple[UserApiKey, User] | None) -> AsyncMock:
    """Build an AsyncSession mock whose execute() returns the given row."""
    session = AsyncMock()
    exec_result = MagicMock()
    exec_result.first = MagicMock(return_value=row_tuple)
    session.execute = AsyncMock(return_value=exec_result)
    session.commit = AsyncMock()
    return session


@pytest.mark.asyncio
async def test_valid_key_returns_authcontext():
    user = _make_user()
    key, full_key = _make_key(user)
    session = _session_returning((key, user))

    ctx = await authenticate_api_key(full_key, session=session)

    assert ctx.auth_method == "api_key"
    assert ctx.user_id == user.id
    assert ctx.api_key_id == key.id
    assert ctx.user_tid == user.telegram_id
    assert ctx.scopes == {"vault:read", "vault:write"}
    # last_used_at must be bumped and committed.
    session.commit.assert_awaited_once()
    assert key.last_used_at is not None


@pytest.mark.asyncio
async def test_unknown_key_raises_invalid_api_key():
    session = _session_returning(None)
    with pytest.raises(AuthError) as excinfo:
        await authenticate_api_key("ck_live_nonexistent_xxxxxxxxxxxxxxxxxxxx", session=session)
    assert excinfo.value.code == "invalid_api_key"
    assert excinfo.value.status_code == 401


@pytest.mark.asyncio
async def test_expired_key_raises_api_key_expired():
    user = _make_user()
    key, full_key = _make_key(user, expires_in=timedelta(seconds=-1))
    session = _session_returning((key, user))

    with pytest.raises(AuthError) as excinfo:
        await authenticate_api_key(full_key, session=session)
    assert excinfo.value.code == "api_key_expired"
    assert excinfo.value.status_code == 401


@pytest.mark.asyncio
async def test_insufficient_scope_raises_403():
    user = _make_user()
    key, full_key = _make_key(user, scopes=["vault:read"])
    session = _session_returning((key, user))

    with pytest.raises(AuthError) as excinfo:
        await authenticate_api_key(
            full_key, session=session, required_scopes={"vault:write"}
        )
    assert excinfo.value.code == "insufficient_scope"
    assert excinfo.value.status_code == 403


@pytest.mark.asyncio
async def test_required_scopes_satisfied_passes():
    user = _make_user()
    key, full_key = _make_key(user, scopes=["vault:read", "vault:write", "vault:admin"])
    session = _session_returning((key, user))

    ctx = await authenticate_api_key(
        full_key, session=session, required_scopes={"vault:write"}
    )
    assert ctx.scopes >= {"vault:write"}


@pytest.mark.asyncio
async def test_ops_scope_on_api_key_is_rejected():
    """Defence in depth: API keys must never carry ops:* scopes."""
    user = _make_user()
    key, full_key = _make_key(user, scopes=["vault:read", "ops:admin"])
    session = _session_returning((key, user))

    with pytest.raises(AuthError) as excinfo:
        await authenticate_api_key(full_key, session=session)
    assert excinfo.value.code == "insufficient_scope"


@pytest.mark.asyncio
async def test_async_dispatcher_routes_api_key_to_db_path():
    user = _make_user()
    key, full_key = _make_key(user)
    session = _session_returning((key, user))

    ctx = await require_api_auth_async(
        f"Bearer {full_key}", session=session
    )
    assert ctx.auth_method == "api_key"
    assert ctx.user_id == user.id


@pytest.mark.asyncio
async def test_async_dispatcher_falls_through_to_jwt_path_for_non_ck_live():
    """A non-ck_live bearer must be delegated to the sync JWT validator.

    The JWT here is deliberately malformed — we expect an HTTPException
    (not an AuthError), proving the fall-through executes the sync
    path rather than the DB-backed code.
    """
    session = _session_returning(None)
    with pytest.raises(HTTPException) as excinfo:
        await require_api_auth_async(
            "Bearer not-a-valid-jwt", session=session
        )
    assert excinfo.value.status_code == 401


@pytest.mark.asyncio
async def test_async_dispatcher_missing_authorization():
    session = _session_returning(None)
    with pytest.raises(HTTPException) as excinfo:
        await require_api_auth_async(None, session=session)
    assert excinfo.value.status_code == 401


def test_auth_error_carries_code_and_status():
    err = AuthError("invalid_api_key", 401)
    assert err.code == "invalid_api_key"
    assert err.status_code == 401
    # Default message derived from code.
    assert "invalid" in str(err)

    err2 = AuthError("insufficient_scope", 403, message="need vault:write")
    assert err2.message == "need vault:write"
