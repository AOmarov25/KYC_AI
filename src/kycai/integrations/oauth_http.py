"""HTTP-side OAuth helpers — authorize URL construction, code →
token exchange, device-code start / poll, best-effort revoke.

Kept separate from ``oauth.py`` (the Redis state machine) so the
state-machine tests stay deterministic with zero httpx-touching code,
and so the network surface is a single bounded module.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import httpx

from kycai.config.settings import Settings, get_settings
from kycai.integrations.provider_base import (
    IntegrationError,
    IntegrationUnavailable,
)
from kycai.integrations.provider_configs import ProviderConfig


_DEFAULT_TIMEOUT = httpx.Timeout(15.0, connect=5.0)


# ----------------------------- exceptions ----------------------------------


class OAuthExchangeError(IntegrationError):
    """Provider-side rejection or transport failure during code exchange."""


class OAuthDevicePending(IntegrationError):
    """User has not yet authorized the device.  Caller keeps polling
    on the provider-advertised interval."""


class OAuthDeviceDenied(IntegrationError):
    """User explicitly denied the device code."""


class OAuthDeviceExpired(IntegrationError):
    """Device code TTL elapsed before user authorized."""


# ----------------------------- value objects -------------------------------


@dataclass(frozen=True)
class TokenResponse:
    """Normalised provider token response.

    Providers vary in field naming (Google uses ``expires_in``, Slack
    skips ``refresh_token`` for user tokens, GitHub uses
    ``access_token`` without an expiry).  This dataclass picks the
    canonical pieces the bot needs."""

    access_token: str
    refresh_token: str | None
    expires_at: datetime | None
    scopes: tuple[str, ...]
    raw: dict[str, Any]  # full provider payload for forensic logs


@dataclass(frozen=True)
class DeviceCodePayload:
    """Output of ``request_device_code`` — what the bot has to show
    the user.  ``poll_interval_s`` is provider-advertised; we honour
    it rather than picking a fixed cadence."""

    device_code: str
    user_code: str
    verification_uri: str
    verification_uri_complete: str | None
    expires_in_s: int
    poll_interval_s: int
    raw: dict[str, Any]


# ----------------------------- PKCE ----------------------------------------


def generate_code_verifier(length: int = 64) -> str:
    """RFC 7636 §4.1: 43..128 chars, [A-Z a-z 0-9 ``-._~``]."""
    if length < 43 or length > 128:
        raise ValueError("code_verifier length must be 43..128")
    return secrets.token_urlsafe(length)[:length]


def derive_code_challenge(verifier: str) -> str:
    """RFC 7636 §4.2: S256 challenge = base64url(SHA256(verifier))."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


# ----------------------------- URL construction ----------------------------


def redirect_uri_for(
    config: ProviderConfig, *, settings: Settings | None = None
) -> str:
    """Provider-specific full redirect URI.  We don't allow per-call
    overrides — provider apps are registered with a single fixed URI."""
    s = settings or get_settings()
    base = s.cloud_oauth_redirect_base_url.rstrip("/")
    return f"{base}/{config.name}"


def build_authorize_url(
    config: ProviderConfig,
    *,
    state: str,
    code_challenge: str | None = None,
    settings: Settings | None = None,
) -> str:
    """Construct the provider's authorize-URL.  Caller is responsible
    for issuing ``state`` via ``OAuthFlow.create_state`` first."""
    client_id, _ = config.credentials(settings)
    params = {
        "client_id": client_id,
        "response_type": "code",
        "redirect_uri": redirect_uri_for(config, settings=settings),
        "scope": " ".join(config.scopes),
        "state": state,
        **config.extra_auth_params,
    }
    if config.use_pkce:
        if not code_challenge:
            raise OAuthExchangeError(
                f"{config.name} requires PKCE; pass code_challenge="
            )
        params["code_challenge"] = code_challenge
        params["code_challenge_method"] = "S256"
    return f"{config.auth_url}?{urlencode(params)}"


# ----------------------------- code exchange -------------------------------


async def exchange_code(
    config: ProviderConfig,
    *,
    code: str,
    code_verifier: str | None = None,
    settings: Settings | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> TokenResponse:
    """POST the authorization code to the provider's token endpoint."""
    client_id, client_secret = config.credentials(settings)
    payload = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri_for(config, settings=settings),
        "client_id": client_id,
    }
    if client_secret:
        payload["client_secret"] = client_secret
    if config.use_pkce:
        if not code_verifier:
            raise OAuthExchangeError(
                f"{config.name} requires PKCE code_verifier"
            )
        payload["code_verifier"] = code_verifier

    return await _post_token(
        config.token_url, payload, http_client=http_client
    )


# ----------------------------- device flow ---------------------------------


async def request_device_code(
    config: ProviderConfig,
    *,
    settings: Settings | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> DeviceCodePayload:
    """Start a device-code flow.  Caller must have already checked
    ``config.supports_device_flow``."""
    if not config.device_auth_url:
        raise IntegrationUnavailable(
            f"{config.display_name} does not support device-code flow"
        )
    client_id, _ = config.credentials(settings)
    payload: dict[str, Any] = {"client_id": client_id}
    if config.scopes:
        payload["scope"] = " ".join(config.scopes)

    client = http_client or httpx.AsyncClient(timeout=_DEFAULT_TIMEOUT)
    close_after = http_client is None
    try:
        resp = await client.post(
            config.device_auth_url,
            data=payload,
            headers={"Accept": "application/json"},
        )
    finally:
        if close_after:
            await client.aclose()

    if resp.status_code >= 400:
        raise OAuthExchangeError(
            f"device_code start: HTTP {resp.status_code}: {resp.text[:200]}"
        )
    data = resp.json()
    return DeviceCodePayload(
        device_code=data["device_code"],
        user_code=data["user_code"],
        verification_uri=data.get("verification_uri")
        or data.get("verification_url", ""),
        verification_uri_complete=data.get("verification_uri_complete"),
        expires_in_s=int(data.get("expires_in", 600)),
        poll_interval_s=int(data.get("interval", 5)),
        raw=data,
    )


async def poll_device_token(
    config: ProviderConfig,
    *,
    device_code: str,
    settings: Settings | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> TokenResponse:
    """One poll cycle.  Returns a ``TokenResponse`` on success, raises
    ``OAuthDevicePending`` (caller sleeps + retries), ``OAuthDeviceDenied``,
    or ``OAuthDeviceExpired``."""
    if not config.device_token_url:
        raise IntegrationUnavailable(
            f"{config.display_name} does not support device-code flow"
        )
    client_id, client_secret = config.credentials(settings)
    payload = {
        "client_id": client_id,
        "device_code": device_code,
        # Microsoft + Google use slightly different grant type strings
        # for device code; we prefer the RFC 8628 spelling and fall
        # back to legacy on provider rejection.
        "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
    }
    if client_secret:
        payload["client_secret"] = client_secret

    client = http_client or httpx.AsyncClient(timeout=_DEFAULT_TIMEOUT)
    close_after = http_client is None
    try:
        resp = await client.post(
            config.device_token_url,
            data=payload,
            headers={"Accept": "application/json"},
        )
    finally:
        if close_after:
            await client.aclose()

    data = resp.json() if resp.content else {}
    if resp.status_code >= 200 and resp.status_code < 300 and "access_token" in data:
        return _normalize_token_response(data)

    err = (data.get("error") or "").lower()
    if err == "authorization_pending":
        raise OAuthDevicePending(err)
    if err == "slow_down":
        # Same as pending semantically; caller should bump the interval.
        raise OAuthDevicePending(err)
    if err == "access_denied":
        raise OAuthDeviceDenied(err)
    if err == "expired_token":
        raise OAuthDeviceExpired(err)
    raise OAuthExchangeError(
        f"device_token poll: HTTP {resp.status_code}: {resp.text[:200]}"
    )


# ----------------------------- revoke --------------------------------------


async def refresh_access_token(
    config: ProviderConfig,
    *,
    refresh_token: str,
    settings: Settings | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> TokenResponse:
    """Exchange a stored refresh_token for a fresh access_token.

    Provider behaviour varies slightly:

    * Google + Microsoft: return a new access_token and reuse the
      original refresh_token (the response either omits ``refresh_token``
      or returns the same value).
    * Dropbox: rotates the refresh_token on every refresh.  Caller MUST
      check ``TokenResponse.refresh_token`` and re-persist if present.
    * Box: long-lived refresh_token, no rotation in V1.
    * GitHub: ``no_refresh_token=true`` flow returns the same token
      indefinitely.

    Caller layer (`adapter_factory.build_adapter`) handles persistence.
    """
    client_id, client_secret = config.credentials(settings)
    payload = {
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": client_id,
    }
    if client_secret:
        payload["client_secret"] = client_secret
    return await _post_token(
        config.token_url, payload, http_client=http_client
    )


async def revoke_token(
    config: ProviderConfig,
    *,
    token: str,
    settings: Settings | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> None:
    """Best-effort revocation.  Failures are logged-then-swallowed by
    the caller; locally-marking the connection ``revoked`` is the
    authoritative action."""
    if not config.revoke_url:
        return
    client_id, client_secret = config.credentials(settings)
    payload = {"token": token, "client_id": client_id}
    if client_secret:
        payload["client_secret"] = client_secret
    client = http_client or httpx.AsyncClient(timeout=_DEFAULT_TIMEOUT)
    close_after = http_client is None
    try:
        await client.post(config.revoke_url, data=payload)
    finally:
        if close_after:
            await client.aclose()


# ----------------------------- helpers -------------------------------------


async def _post_token(
    url: str,
    payload: dict[str, Any],
    *,
    http_client: httpx.AsyncClient | None,
) -> TokenResponse:
    client = http_client or httpx.AsyncClient(timeout=_DEFAULT_TIMEOUT)
    close_after = http_client is None
    try:
        resp = await client.post(
            url,
            data=payload,
            headers={"Accept": "application/json"},
        )
    finally:
        if close_after:
            await client.aclose()

    if resp.status_code >= 400:
        raise OAuthExchangeError(
            f"token exchange: HTTP {resp.status_code}: {resp.text[:300]}"
        )

    data = resp.json()
    if "error" in data:
        raise OAuthExchangeError(
            f"token exchange: {data.get('error')}: "
            f"{data.get('error_description', '')}"
        )
    if "access_token" not in data:
        raise OAuthExchangeError(
            f"token exchange: no access_token in response: {data}"
        )
    return _normalize_token_response(data)


def _normalize_token_response(data: dict[str, Any]) -> TokenResponse:
    """Pick out the canonical fields from a provider payload."""
    scope_raw = data.get("scope") or ""
    if isinstance(scope_raw, list):
        scopes: tuple[str, ...] = tuple(scope_raw)
    else:
        scopes = tuple(s for s in scope_raw.split(" ") if s) or tuple(
            s for s in scope_raw.split(",") if s
        )
    expires_at: datetime | None = None
    expires_in = data.get("expires_in")
    if expires_in is not None:
        try:
            expires_at = datetime.now(UTC) + timedelta(
                seconds=int(expires_in)
            )
        except (TypeError, ValueError):
            expires_at = None
    return TokenResponse(
        access_token=str(data["access_token"]),
        refresh_token=data.get("refresh_token"),
        expires_at=expires_at,
        scopes=scopes,
        raw=data,
    )
