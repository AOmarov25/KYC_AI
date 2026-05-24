"""Build a fresh, ready-to-use provider adapter for a given user.

Responsibility split:

* ``repository`` owns DB rows.
* ``oauth_http`` owns the HTTP token-refresh call.
* ``adapter_factory`` ties them together: loads the connection,
  refreshes the access_token if it's expired (or close to it),
  persists the new tokens, and instantiates the provider-specific
  adapter class.

Adapter classes themselves know nothing about the database or about
refresh — they take a plain ``access_token`` string and call the
provider API.  This keeps adapters narrow + trivially mockable.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from kycai.config.settings import Settings, get_settings
from kycai.integrations.oauth_http import (
    OAuthExchangeError,
    refresh_access_token,
)
from kycai.integrations.provider_base import (
    CloudIntegration,
    IntegrationError,
    IntegrationUnavailable,
)
from kycai.integrations.provider_configs import (
    ProviderConfig,
    get_provider_config,
)
from kycai.integrations.repository import (
    CloudConnection,
    get_connection,
    mark_connection_status,
    update_access_token,
)
from kycai.integrations.tokens import (
    decrypt_refresh_token,
    encrypt_refresh_token,
)


# Margin so we refresh slightly before a token expires — avoids the
# race where the access_token is checked as "valid", then the actual
# call lands after expiry.
REFRESH_LEEWAY = timedelta(seconds=60)


class ConnectionMissing(IntegrationError):
    """User has no active connection for this provider."""


class ConnectionRevoked(IntegrationError):
    """Connection exists but is marked revoked/error and cannot serve
    requests until the user reconnects."""


# ----------------------------- adapter registry ----------------------------


def _import_adapter_class(provider: str) -> type:
    """Lazy import — keeps the adapter modules out of the import graph
    for callers that only need the factory's existence (tests, type
    checks)."""
    if provider == "gdrive":
        from kycai.integrations.gdrive import GoogleDriveAdapter
        return GoogleDriveAdapter
    if provider == "dropbox":
        from kycai.integrations.dropbox import DropboxAdapter
        return DropboxAdapter
    if provider == "onedrive":
        from kycai.integrations.onedrive import OneDriveAdapter
        return OneDriveAdapter
    if provider == "box":
        from kycai.integrations.box import BoxAdapter
        return BoxAdapter
    if provider == "github":
        from kycai.integrations.github import GitHubAdapter
        return GitHubAdapter
    if provider == "slack":
        from kycai.integrations.slack import SlackAdapter
        return SlackAdapter
    raise IntegrationUnavailable(
        f"adapter for '{provider}' not implemented yet"
    )


# ----------------------------- public API ----------------------------------


async def build_adapter(
    session: AsyncSession,
    *,
    user_tid: int,
    provider: str,
    settings: Settings | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> CloudIntegration:
    """Returns an adapter ready to make provider API calls.

    Refreshes the access_token if it's expired (or within
    ``REFRESH_LEEWAY``); persists the new token back to the row.

    Raises:
        ``ConnectionMissing`` — no active connection for this user.
        ``ConnectionRevoked`` — connection exists but is revoked/error.
        ``IntegrationUnavailable`` — provider unknown or credentials
            missing in Settings.
        ``OAuthExchangeError`` — refresh call rejected by provider.
    """
    cfg = get_provider_config(provider)
    connection = await get_connection(
        session, user_tid=user_tid, provider=provider
    )
    if connection is None:
        raise ConnectionMissing(
            f"no active {cfg.display_name} connection for user"
        )
    if connection.status != "active":
        raise ConnectionRevoked(
            f"{cfg.display_name} connection is "
            f"{connection.status} — reconnect via /connect"
        )

    access_token = await _ensure_fresh_access_token(
        session,
        connection=connection,
        config=cfg,
        settings=settings,
        http_client=http_client,
    )

    adapter_cls = _import_adapter_class(provider)
    return adapter_cls(  # type: ignore[no-any-return]
        access_token=access_token,
        config=cfg,
        http_client=http_client,
    )


# ----------------------------- internals -----------------------------------


async def _ensure_fresh_access_token(
    session: AsyncSession,
    *,
    connection: CloudConnection,
    config: ProviderConfig,
    settings: Settings | None,
    http_client: httpx.AsyncClient | None,
) -> str:
    """Decrypt the cached access_token if valid; otherwise refresh +
    persist a new one and return it."""
    now = datetime.now(UTC)
    cached_valid = (
        connection.access_token_enc is not None
        and connection.access_expires_at is not None
        and connection.access_expires_at - REFRESH_LEEWAY > now
    )
    if cached_valid:
        return decrypt_refresh_token(
            connection.access_token_enc,  # type: ignore[arg-type]
            settings=settings,
        )

    refresh_plain = decrypt_refresh_token(
        connection.refresh_token_enc, settings=settings
    )
    try:
        fresh = await refresh_access_token(
            config,
            refresh_token=refresh_plain,
            settings=settings,
            http_client=http_client,
        )
    except OAuthExchangeError as exc:
        try:
            from kycai.observability.integrations_metrics import record_refresh
            record_refresh(provider=connection.provider, outcome="error")
        except ImportError:
            pass
        # Provider rejected our refresh_token (revoked, scope changed,
        # client_id rotated etc.).  Flip the connection to ``error``
        # so the bot surfaces a "reconnect" hint.
        await mark_connection_status(
            session,
            connection_id=connection.id,
            status="error",
            last_error=str(exc)[:300],
        )
        await session.commit()
        raise

    try:
        from kycai.observability.integrations_metrics import record_refresh
        record_refresh(provider=connection.provider, outcome="ok")
    except ImportError:
        pass

    access_enc = encrypt_refresh_token(fresh.access_token, settings=settings)
    # Some providers (Dropbox) rotate the refresh_token on every refresh.
    # If we got a new one back, re-persist it; otherwise leave the
    # original.
    if fresh.refresh_token and fresh.refresh_token != refresh_plain:
        # Re-encrypt the new refresh_token in place via repository's
        # upsert_connection — preserving the row id is fine since
        # `(user_tid, provider, account_id)` is unchanged.
        from kycai.integrations.repository import upsert_connection
        await upsert_connection(
            session,
            user_tid=connection.user_tid,
            provider=connection.provider,
            account_id=connection.account_id,
            account_label=connection.account_label,
            refresh_token_enc=encrypt_refresh_token(
                fresh.refresh_token, settings=settings
            ),
            access_token_enc=access_enc,
            access_expires_at=fresh.expires_at,
            scopes=list(fresh.scopes) or connection.scopes,
        )
    else:
        await update_access_token(
            session,
            connection_id=connection.id,
            access_token_enc=access_enc,
            access_expires_at=fresh.expires_at
            or now + timedelta(seconds=3600),
        )
    await session.commit()

    return fresh.access_token
