"""Unit tests for ``kycai.integrations.oauth_http`` — HTTP-side OAuth
exchange + device-code helpers.

Uses ``httpx.MockTransport`` to inject deterministic provider
responses, so the tests stay zero-network.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from kycai.integrations.oauth_http import (
    DeviceCodePayload,
    OAuthDeviceDenied,
    OAuthDeviceExpired,
    OAuthDevicePending,
    OAuthExchangeError,
    TokenResponse,
    build_authorize_url,
    derive_code_challenge,
    exchange_code,
    generate_code_verifier,
    poll_device_token,
    redirect_uri_for,
    request_device_code,
    revoke_token,
)
from kycai.integrations.provider_configs import get_provider_config


class _Settings:
    """Stand-in covering only the OAuth fields oauth_http reads."""

    def __init__(
        self,
        *,
        client_id: str = "fake_client_id",
        client_secret: str = "fake_client_secret",
        redirect_base: str = "https://api.example.test/oauth/v1/callback",
    ) -> None:
        # Mirror every per-provider attribute Settings owns.
        for prov in (
            "gdrive",
            "dropbox",
            "onedrive",
            "box",
            "github",
            "slack",
        ):
            setattr(self, f"oauth_{prov}_client_id", client_id)
            setattr(self, f"oauth_{prov}_client_secret", client_secret)
        self.cloud_oauth_redirect_base_url = redirect_base


def _ok_response(payload: dict[str, Any]) -> httpx.Response:
    return httpx.Response(200, json=payload)


# ----------------------------- PKCE ----------------------------------------


def test_generate_code_verifier_length() -> None:
    v = generate_code_verifier()
    assert 43 <= len(v) <= 128


def test_generate_code_verifier_bounds() -> None:
    with pytest.raises(ValueError):
        generate_code_verifier(20)
    with pytest.raises(ValueError):
        generate_code_verifier(200)


def test_derive_code_challenge_deterministic() -> None:
    verifier = "x" * 64
    c1 = derive_code_challenge(verifier)
    c2 = derive_code_challenge(verifier)
    assert c1 == c2
    # base64url without padding
    assert "=" not in c1
    assert "/" not in c1
    assert "+" not in c1


# ----------------------------- authorize URL -------------------------------


def test_redirect_uri_for_appends_provider() -> None:
    settings = _Settings()
    cfg = get_provider_config("dropbox")
    assert redirect_uri_for(cfg, settings=settings) == (  # type: ignore[arg-type]
        "https://api.example.test/oauth/v1/callback/dropbox"
    )


def test_build_authorize_url_includes_state_and_scope() -> None:
    settings = _Settings()
    cfg = get_provider_config("gdrive")
    url = build_authorize_url(
        cfg, state="abc123", settings=settings  # type: ignore[arg-type]
    )
    assert url.startswith(cfg.auth_url + "?")
    assert "state=abc123" in url
    assert "client_id=fake_client_id" in url
    # Scopes joined by " ", url-encoded as "+"
    assert "drive.readonly" in url
    assert "access_type=offline" in url


def test_build_authorize_url_pkce() -> None:
    settings = _Settings()
    cfg = get_provider_config("dropbox")
    verifier = generate_code_verifier()
    challenge = derive_code_challenge(verifier)
    url = build_authorize_url(
        cfg,
        state="s",
        code_challenge=challenge,
        settings=settings,  # type: ignore[arg-type]
    )
    assert "code_challenge=" + challenge in url
    assert "code_challenge_method=S256" in url


def test_build_authorize_url_pkce_required() -> None:
    settings = _Settings()
    cfg = get_provider_config("dropbox")
    with pytest.raises(OAuthExchangeError):
        build_authorize_url(cfg, state="s", settings=settings)  # type: ignore[arg-type]


# ----------------------------- code exchange -------------------------------


@pytest.mark.asyncio
async def test_exchange_code_success() -> None:
    settings = _Settings()
    cfg = get_provider_config("gdrive")

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path.endswith("/token")
        data = dict(req.url.params)
        # data is in body, not query — parse:
        body = dict(item.split("=", 1) for item in req.content.decode().split("&"))
        assert body["grant_type"] == "authorization_code"
        assert body["code"] == "auth_code_xyz"
        assert body["client_id"] == "fake_client_id"
        return _ok_response(
            {
                "access_token": "at_xyz",
                "refresh_token": "rt_xyz",
                "expires_in": 3600,
                "scope": "drive.readonly drive.file",
                "token_type": "Bearer",
            }
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        tokens = await exchange_code(
            cfg,
            code="auth_code_xyz",
            settings=settings,  # type: ignore[arg-type]
            http_client=client,
        )
    assert tokens.access_token == "at_xyz"
    assert tokens.refresh_token == "rt_xyz"
    assert tokens.expires_at is not None
    assert tokens.scopes == ("drive.readonly", "drive.file")


@pytest.mark.asyncio
async def test_exchange_code_provider_error() -> None:
    settings = _Settings()
    cfg = get_provider_config("gdrive")

    def handler(req: httpx.Request) -> httpx.Response:
        return _ok_response(
            {"error": "invalid_grant", "error_description": "bad code"}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(OAuthExchangeError):
            await exchange_code(
                cfg,
                code="bad",
                settings=settings,  # type: ignore[arg-type]
                http_client=client,
            )


@pytest.mark.asyncio
async def test_exchange_code_http_error() -> None:
    settings = _Settings()
    cfg = get_provider_config("gdrive")

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(OAuthExchangeError):
            await exchange_code(
                cfg,
                code="x",
                settings=settings,  # type: ignore[arg-type]
                http_client=client,
            )


# ----------------------------- device flow ---------------------------------


@pytest.mark.asyncio
async def test_request_device_code_payload_shape() -> None:
    settings = _Settings()
    cfg = get_provider_config("gdrive")

    def handler(req: httpx.Request) -> httpx.Response:
        assert "device/code" in req.url.path
        return _ok_response(
            {
                "device_code": "dc1",
                "user_code": "ABCD-EFGH",
                "verification_uri": "https://example.test/device",
                "verification_uri_complete": "https://example.test/device?u=ABCD-EFGH",
                "expires_in": 600,
                "interval": 5,
            }
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        payload = await request_device_code(
            cfg, settings=settings, http_client=client  # type: ignore[arg-type]
        )
    assert isinstance(payload, DeviceCodePayload)
    assert payload.device_code == "dc1"
    assert payload.user_code == "ABCD-EFGH"
    assert payload.expires_in_s == 600
    assert payload.poll_interval_s == 5


@pytest.mark.asyncio
async def test_poll_device_token_pending() -> None:
    settings = _Settings()
    cfg = get_provider_config("gdrive")

    def handler(req: httpx.Request) -> httpx.Response:
        return _ok_response({"error": "authorization_pending"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(OAuthDevicePending):
            await poll_device_token(
                cfg,
                device_code="dc1",
                settings=settings,  # type: ignore[arg-type]
                http_client=client,
            )


@pytest.mark.asyncio
async def test_poll_device_token_slow_down_is_pending() -> None:
    settings = _Settings()
    cfg = get_provider_config("gdrive")

    def handler(req: httpx.Request) -> httpx.Response:
        return _ok_response({"error": "slow_down"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(OAuthDevicePending):
            await poll_device_token(
                cfg,
                device_code="dc1",
                settings=settings,  # type: ignore[arg-type]
                http_client=client,
            )


@pytest.mark.asyncio
async def test_poll_device_token_denied() -> None:
    settings = _Settings()
    cfg = get_provider_config("gdrive")

    def handler(req: httpx.Request) -> httpx.Response:
        return _ok_response({"error": "access_denied"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(OAuthDeviceDenied):
            await poll_device_token(
                cfg,
                device_code="dc1",
                settings=settings,  # type: ignore[arg-type]
                http_client=client,
            )


@pytest.mark.asyncio
async def test_poll_device_token_expired() -> None:
    settings = _Settings()
    cfg = get_provider_config("gdrive")

    def handler(req: httpx.Request) -> httpx.Response:
        return _ok_response({"error": "expired_token"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(OAuthDeviceExpired):
            await poll_device_token(
                cfg,
                device_code="dc1",
                settings=settings,  # type: ignore[arg-type]
                http_client=client,
            )


@pytest.mark.asyncio
async def test_poll_device_token_success() -> None:
    settings = _Settings()
    cfg = get_provider_config("gdrive")

    def handler(req: httpx.Request) -> httpx.Response:
        return _ok_response(
            {
                "access_token": "at_dev",
                "refresh_token": "rt_dev",
                "expires_in": 3600,
                "scope": "drive.readonly",
            }
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        tokens = await poll_device_token(
            cfg,
            device_code="dc1",
            settings=settings,  # type: ignore[arg-type]
            http_client=client,
        )
    assert tokens.access_token == "at_dev"
    assert tokens.refresh_token == "rt_dev"


# ----------------------------- revoke --------------------------------------


@pytest.mark.asyncio
async def test_revoke_token_calls_endpoint_when_present() -> None:
    settings = _Settings()
    cfg = get_provider_config("gdrive")
    seen: dict[str, Any] = {"called": False}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["called"] = True
        return _ok_response({})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        await revoke_token(
            cfg,
            token="rt_xyz",
            settings=settings,  # type: ignore[arg-type]
            http_client=client,
        )
    assert seen["called"]


@pytest.mark.asyncio
async def test_revoke_token_noop_when_no_endpoint() -> None:
    settings = _Settings()
    cfg = get_provider_config("onedrive")  # no revoke_url
    # No assertion — just verify it doesn't raise / hit the network.
    await revoke_token(cfg, token="x", settings=settings)  # type: ignore[arg-type]


# ----------------------------- credentials missing -------------------------


def test_credentials_missing_raises() -> None:
    from kycai.integrations.provider_base import IntegrationUnavailable

    class _Empty(_Settings):
        def __init__(self) -> None:
            super().__init__(client_id="", client_secret="")

    cfg = get_provider_config("gdrive")
    with pytest.raises(IntegrationUnavailable):
        cfg.credentials(_Empty())  # type: ignore[arg-type]
