"""FastAPI router — OAuth callback surface for cloud integrations.

Single public endpoint:

    GET /oauth/v1/callback/{provider}?code=<...>&state=<...>

The browser hits this after the user clicks "Authorize" on a redirect-
flow provider (Dropbox / Box / Slack).  We:

  1. Look up the provider config (404 on unknown name).
  2. Atomically consume the state token (`OAuthFlow.consume_state`) —
     this gives single-use semantics: a leaked / double-fired callback
     can't replay.
  3. Exchange the authorization code for refresh + access tokens.
  4. Fernet-encrypt the refresh token and upsert the connection row.
  5. Issue a fresh short-lived deep-link token, render a static HTML
     page with a "Open Telegram" button that resolves to
     ``tg://resolve?domain=...&start=oauth_done_<token>``.  The bot's
     ``/start`` handler picks up the deep-link, looks up the original
     user, and sends a confirmation DM.

Errors are rendered as the same template with an error banner so the
user always lands somewhere readable; details are logged for ops.

Device-flow providers (Google Drive / OneDrive / GitHub) do NOT hit
this endpoint — they exchange the code inside the Telegram poll loop
in ``integrations_commands.py``.
"""

from __future__ import annotations

import secrets
from pathlib import Path
from typing import Any

import structlog
from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from kycai.config.settings import get_settings
from kycai.integrations.oauth import (
    OAuthFlow,
    OAuthStateExpired,
    OAuthStateInvalid,
)
from kycai.integrations.oauth_http import (
    OAuthExchangeError,
    exchange_code,
)
from kycai.integrations.provider_base import IntegrationUnavailable
from kycai.integrations.provider_configs import get_provider_config
from kycai.integrations.repository import upsert_connection
from kycai.integrations.tokens import encrypt_refresh_token

log = structlog.get_logger(__name__)


_TEMPLATES_DIR = Path(__file__).parent / "templates"
templates = Jinja2Templates(directory=str(_TEMPLATES_DIR))


# Bot deep-link handoff: we issue a one-shot token here, store
# `(user_tid, provider, account_label, status)` in Redis under
# ``oauth:done:<token>`` with a 10-minute TTL; the bot's
# ``/start oauth_done_<token>`` handler consumes it and DMs the user.
DEEPLINK_TTL_S = 600
DEEPLINK_KEY_PREFIX = "oauth:done:"


router = APIRouter(prefix="/oauth/v1", tags=["cloud-integrations"])


# ----------------------------- dependencies --------------------------------


def _bot_username() -> str:
    """Public bot handle (without @) used for the tg:// deep-link.
    Falls back to a known default; admins override via env if needed."""
    return get_settings().telegram_bot_username or "uncensoredkyc_bot"


def _session_factory(request: Request) -> Any:
    factory = getattr(request.app.state, "session_factory", None)
    if factory is None:
        raise HTTPException(503, "session factory unavailable")
    return factory


def _redis(request: Request) -> Any:
    redis = getattr(request.app.state, "redis", None)
    if redis is None:
        raise HTTPException(503, "redis unavailable")
    return redis


def _feature_enabled() -> bool:
    return bool(get_settings().cloud_integrations_enabled)


# ----------------------------- main callback -------------------------------


@router.get("/callback/{provider}", response_class=HTMLResponse)
async def oauth_callback(
    request: Request,
    provider: str,
    code: str | None = Query(None),
    state: str | None = Query(None),
    error: str | None = Query(None),
) -> HTMLResponse:
    """OAuth redirect target.  Always returns HTML — the user is in a
    browser, not an API client.  Status codes intentionally stay in
    the 2xx range even on user-recoverable errors so non-tech users
    aren't confronted with browser error pages."""

    if not _feature_enabled():
        return _render_error(
            request, "Cloud integrations are disabled.", status_label="503"
        )

    # Provider rejection (user clicked "Cancel" or similar).
    if error:
        log.info("oauth.callback.provider_error", provider=provider, error=error)
        return _render_error(
            request,
            f"Authorization was cancelled or refused ({error}).",
            status_label="cancelled",
        )

    if not code or not state:
        return _render_error(
            request, "Missing code or state parameter.", status_label="400"
        )

    # 1) Provider config (404 on unknown name).
    try:
        config = get_provider_config(provider)
    except IntegrationUnavailable:
        return _render_error(
            request,
            "Unknown provider — link may be stale or tampered.",
            status_label="404",
        )

    # 2) State consume (atomic; single-use).
    redis = _redis(request)
    flow = OAuthFlow(redis)
    try:
        state_record = await flow.consume_state(
            state, expected_provider=provider
        )
    except OAuthStateExpired:
        return _render_error(
            request,
            "Link expired or already used. Run /connect again.",
            status_label="expired",
        )
    except OAuthStateInvalid:
        return _render_error(
            request,
            "Link verification failed (provider mismatch).",
            status_label="invalid",
        )

    # 3) Code → tokens.
    try:
        tokens = await exchange_code(
            config,
            code=code,
            code_verifier=state_record.code_verifier,
        )
    except OAuthExchangeError as exc:
        log.warning(
            "oauth.callback.exchange_failed",
            provider=provider,
            tid=state_record.user_tid,
            err=str(exc)[:300],
        )
        return _render_error(
            request,
            "Provider rejected the authorization. Try /connect again.",
            status_label="exchange_failed",
        )
    except IntegrationUnavailable as exc:
        return _render_error(
            request, str(exc), status_label="not_configured"
        )

    # 4) Persist connection.
    if not tokens.refresh_token:
        # Some providers (Slack user tokens, GitHub non-app) don't
        # issue refresh tokens.  We require one for V1 so the bot can
        # operate across sessions — surface this clearly.
        log.warning(
            "oauth.callback.no_refresh_token",
            provider=provider,
            tid=state_record.user_tid,
        )
        return _render_error(
            request,
            "Provider did not issue a refresh token; reconnect with the "
            "'offline_access' / 'always-on' option enabled.",
            status_label="no_refresh_token",
        )

    refresh_enc = encrypt_refresh_token(tokens.refresh_token)
    access_enc = (
        encrypt_refresh_token(tokens.access_token)
        if tokens.access_token
        else None
    )

    factory = _session_factory(request)
    async with factory() as session:
        connection = await upsert_connection(
            session,
            user_tid=state_record.user_tid,
            provider=provider,
            account_id=_account_id_from_tokens(provider, tokens),
            account_label=_account_label_from_tokens(provider, tokens),
            refresh_token_enc=refresh_enc,
            access_token_enc=access_enc,
            access_expires_at=tokens.expires_at,
            scopes=list(tokens.scopes) or list(config.scopes),
        )
        await session.commit()

    # 5) Deep-link token for the bot DM handoff.
    deeplink_token = secrets.token_urlsafe(16)
    payload = (
        f"{state_record.user_tid}|{provider}|"
        f"{(connection.account_label or '').replace('|', '_')}"
    )
    await redis.set(
        DEEPLINK_KEY_PREFIX + deeplink_token,
        payload,
        ex=DEEPLINK_TTL_S,
    )

    return _render_success(
        request,
        provider_display=config.display_name,
        account_label=connection.account_label,
        deeplink_token=deeplink_token,
        bot_username=_bot_username(),
    )


# ----------------------------- helpers -------------------------------------


def _account_id_from_tokens(provider: str, tokens: Any) -> str:
    """Pull the provider-native user id out of the raw payload.

    V1: providers don't always include the id on the token response
    (Google does via id_token, Dropbox via account_id, others require a
    follow-up /me call).  Where missing, we synthesise a stable
    placeholder from the token bytes so the UNIQUE constraint still
    holds; I3+ adapters replace this with a real /me lookup.
    """
    raw = getattr(tokens, "raw", {}) or {}
    for key in ("account_id", "id", "user_id", "sub"):
        v = raw.get(key)
        if v:
            return str(v)
    # Slack v2 nests it
    auth_user = raw.get("authed_user")
    if isinstance(auth_user, dict) and auth_user.get("id"):
        return str(auth_user["id"])
    # Stable fallback derived from the access token (deterministic).
    return f"_unknown_{provider}_{hash(tokens.access_token) & 0xFFFFFFFF:08x}"


def _account_label_from_tokens(provider: str, tokens: Any) -> str | None:
    raw = getattr(tokens, "raw", {}) or {}
    for key in ("email", "user_email", "login", "name", "team_name"):
        v = raw.get(key)
        if v:
            return str(v)
    return None


def _render_success(
    request: Request,
    *,
    provider_display: str,
    account_label: str | None,
    deeplink_token: str,
    bot_username: str,
) -> HTMLResponse:
    deep_link = f"tg://resolve?domain={bot_username}&start=oauth_done_{deeplink_token}"
    http_link = f"https://t.me/{bot_username}?start=oauth_done_{deeplink_token}"
    return templates.TemplateResponse(
        request,
        "integrations_oauth_complete.html",
        {
            "request": request,
            "ok": True,
            "provider": provider_display,
            "account": account_label or "",
            "deep_link": deep_link,
            "http_link": http_link,
        },
    )


def _render_error(
    request: Request, message: str, *, status_label: str
) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "integrations_oauth_complete.html",
        {
            "request": request,
            "ok": False,
            "message": message,
            "status_label": status_label,
            "deep_link": None,
            "http_link": None,
        },
    )
