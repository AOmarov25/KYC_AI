"""Unit tests for kycai.llm.tenancy — mocked LiteLLM admin API."""

from __future__ import annotations

import uuid
from unittest.mock import patch

import pytest

from kycai.db.models import User
from kycai.llm import tenancy


@pytest.fixture
def fake_settings(tmp_path):
    """Settings double with inline encryption keys (32-byte urlsafe)."""

    class S:
        litellm_proxy_url = "http://litellm-proxy:4000/v1"
        litellm_master_key = "sk-test-master"
        # 32 raw bytes, base64-urlsafe-encoded (deterministic for the test).
        token_encryption_key = "a3xhps9-CgoCAKSBn1dAdP3ftWWjIZhH2X8bFraZWYY="
        token_keyring = (b"a3xhps9-CgoCAKSBn1dAdP3ftWWjIZhH2X8bFraZWYY=",)

    return S()


@pytest.fixture
def fake_user():
    return User(id=uuid.uuid4(), telegram_id=12345)


# ── ensure_team ────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_ensure_team_calls_admin_and_returns_team_id(fake_settings):
    captured: dict = {}

    async def fake_post(path, payload, settings):
        captured["path"] = path
        captured["payload"] = payload
        return {"team_id": "tm_abc123"}

    with patch.object(tenancy, "_admin_post", side_effect=fake_post):
        team_id = await tenancy.ensure_team("default", settings=fake_settings)

    assert team_id == "tm_abc123"
    assert captured["path"] == "/team/new"
    assert captured["payload"]["team_alias"] == "default"
    # Budgets passed through
    assert captured["payload"]["tpm_limit"] == 2_000_000
    assert captured["payload"]["rpm_limit"] == 600
    assert captured["payload"]["max_parallel_requests"] == 32


@pytest.mark.asyncio
async def test_ensure_team_raises_when_response_missing_team_id(fake_settings):
    async def fake_post(path, payload, settings):
        return {}

    with (
        patch.object(tenancy, "_admin_post", side_effect=fake_post),
        pytest.raises(tenancy.TenancyError, match="missing team_id"),
    ):
        await tenancy.ensure_team("default", settings=fake_settings)


# ── ensure_user_key ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_ensure_user_key_new_user_calls_team_then_key(fake_settings, fake_user):
    calls = []

    async def fake_post(path, payload, settings):
        calls.append((path, payload))
        if path == "/team/new":
            return {"team_id": "tm_abc"}
        if path == "/key/generate":
            return {"key": "sk-litellm-user-key-xyz"}
        raise AssertionError(f"unexpected path: {path}")

    with patch.object(tenancy, "_admin_post", side_effect=fake_post):
        key = await tenancy.ensure_user_key(fake_user, settings=fake_settings)

    assert key == "sk-litellm-user-key-xyz"
    assert [c[0] for c in calls] == ["/team/new", "/key/generate"]
    # Row populated
    assert fake_user.litellm_team_id == "default"
    assert fake_user.litellm_virtual_key_id is not None
    # Stored ciphertext, not plaintext
    assert "sk-litellm-user-key-xyz" not in fake_user.litellm_virtual_key_id

    # key_alias derived from telegram_id
    key_payload = calls[1][1]
    assert key_payload["key_alias"] == "tg:12345"
    # metadata carries ids
    assert key_payload["metadata"]["telegram_id"] == 12345
    assert key_payload["metadata"]["user_uuid"] == str(fake_user.id)
    # Phase 7C: new keys ship with tier=free so AutoRouterHook sees it
    assert key_payload["metadata"]["tier"] == "free"
    # user budgets applied
    assert key_payload["rpm_limit"] == 60
    assert key_payload["max_budget"] == 1.0


@pytest.mark.asyncio
async def test_ensure_user_key_idempotent_when_already_set(fake_settings, fake_user):
    # Simulate an already-provisioned user by round-tripping encrypt
    from kycai.crypto.tokens import encrypt_token

    existing_plain = "sk-litellm-existing"
    fake_user.litellm_virtual_key_id = encrypt_token(
        existing_plain, fake_settings.token_encryption_key.encode()
    ).decode()
    fake_user.litellm_team_id = "default"

    async def fake_post(path, payload, settings):
        raise AssertionError("should not call admin API when key already present")

    with patch.object(tenancy, "_admin_post", side_effect=fake_post):
        key = await tenancy.ensure_user_key(fake_user, settings=fake_settings)

    assert key == existing_plain


@pytest.mark.asyncio
async def test_ensure_user_key_uses_uuid_alias_when_no_telegram_id(fake_settings):
    user = User(id=uuid.uuid4(), telegram_id=None)
    captured = []

    async def fake_post(path, payload, settings):
        captured.append((path, payload))
        if path == "/team/new":
            return {"team_id": "tm_abc"}
        return {"key": "sk-no-tg"}

    with patch.object(tenancy, "_admin_post", side_effect=fake_post):
        await tenancy.ensure_user_key(user, settings=fake_settings)

    assert captured[1][1]["key_alias"] == f"uid:{user.id}"


@pytest.mark.asyncio
async def test_ensure_user_key_raises_when_response_missing_key(fake_settings, fake_user):
    async def fake_post(path, payload, settings):
        if path == "/team/new":
            return {"team_id": "tm_abc"}
        return {"something": "else"}

    with (
        patch.object(tenancy, "_admin_post", side_effect=fake_post),
        pytest.raises(tenancy.TenancyError, match="missing 'key'"),
    ):
        await tenancy.ensure_user_key(fake_user, settings=fake_settings)


# ── get_user_key ──────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_get_user_key_returns_none_for_unprovisioned_user(fake_settings):
    user = User(id=uuid.uuid4(), telegram_id=99)
    assert await tenancy.get_user_key(user, settings=fake_settings) is None


@pytest.mark.asyncio
async def test_get_user_key_decrypts_stored_value(fake_settings, fake_user):
    from kycai.crypto.tokens import encrypt_token

    plain = "sk-encoded-stored"
    fake_user.litellm_virtual_key_id = encrypt_token(
        plain, fake_settings.token_encryption_key.encode()
    ).decode()
    assert await tenancy.get_user_key(fake_user, settings=fake_settings) == plain


# ── admin POST error handling ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_admin_post_requires_master_key():
    class NoKey:
        litellm_proxy_url = "http://litellm-proxy:4000/v1"
        litellm_master_key = ""
        token_encryption_key = ""
        token_keyring: tuple = ()

    with pytest.raises(tenancy.TenancyError, match="LITELLM_MASTER_KEY not configured"):
        await tenancy._admin_post("/team/new", {}, NoKey())
