"""Unit tests for the UserApiKey ORM model (Phase 11A Commit 2)."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from kycai.db.models import UserApiKey


def test_instantiation_with_defaults():
    key = UserApiKey(
        user_id=uuid.uuid4(),
        name="local-dev",
        key_prefix="ck_live_abcd",
        key_hash="a" * 64,
    )
    assert key.name == "local-dev"
    assert key.key_prefix == "ck_live_abcd"
    assert key.key_hash == "a" * 64
    assert key.revoked_at is None
    assert key.expires_at is None


def test_is_revoked_reflects_revoked_at():
    key = UserApiKey(
        user_id=uuid.uuid4(),
        name="k",
        key_prefix="ck_live_xxxx",
        key_hash="b" * 64,
    )
    assert not key.is_revoked

    key.revoked_at = datetime.now(timezone.utc)
    assert key.is_revoked


def test_is_expired_nullable():
    """A key with expires_at=None is never expired."""
    key = UserApiKey(
        user_id=uuid.uuid4(),
        name="k",
        key_prefix="ck_live_xxxx",
        key_hash="c" * 64,
    )
    now = datetime.now(timezone.utc)
    assert not key.is_expired(now)


def test_is_expired_before_and_after():
    future = datetime.now(timezone.utc) + timedelta(hours=1)
    past = datetime.now(timezone.utc) - timedelta(hours=1)

    k1 = UserApiKey(
        user_id=uuid.uuid4(),
        name="future",
        key_prefix="ck_live_xxxx",
        key_hash="d" * 64,
        expires_at=future,
    )
    k2 = UserApiKey(
        user_id=uuid.uuid4(),
        name="past",
        key_prefix="ck_live_yyyy",
        key_hash="e" * 64,
        expires_at=past,
    )

    now = datetime.now(timezone.utc)
    assert not k1.is_expired(now)
    assert k2.is_expired(now)


def test_scopes_list_roundtrip():
    key = UserApiKey(
        user_id=uuid.uuid4(),
        name="k",
        key_prefix="ck_live_xxxx",
        key_hash="f" * 64,
        scopes=["vault:read", "vault:admin"],
    )
    assert key.scopes == ["vault:read", "vault:admin"]


def test_table_name_matches_migration():
    assert UserApiKey.__tablename__ == "user_api_keys"
