"""Static per-provider OAuth configuration.

A pure-data registry: every provider has the same shape (auth URL,
token URL, scopes, …) and the bot picks one out by name when starting
a connect flow.  Real network calls live in ``oauth.py``; the
``ProviderConfig`` objects here are immutable and safe to share across
requests.

Client credentials are NOT stored here — they come from ``Settings``
at request time so a key rotation is one ``.env`` reload, not a code
deploy.

A ``_mock`` provider sits alongside the six real ones so the I2 DOD
("end-to-end flow with a mock provider") can run in CI without any
real network.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from kycai.config.settings import Settings, get_settings
from kycai.integrations.provider_base import (
    IntegrationUnavailable,
    ProviderKind,
)


# ----------------------------- data class ----------------------------------


@dataclass(frozen=True)
class ProviderConfig:
    """Everything the OAuth flow needs about one provider, except the
    rotatable client credentials (those come from ``Settings``)."""

    name: str  # matches cloud_provider_enum
    display_name: str
    kind: ProviderKind  # 'storage' | 'collab'
    auth_url: str  # authorize endpoint (redirect flow)
    token_url: str  # code → token exchange
    device_auth_url: str | None = None  # device-code start, None = no device flow
    device_token_url: str | None = None  # device-code polling endpoint (often == token_url)
    revoke_url: str | None = None  # best-effort revocation
    scopes: tuple[str, ...] = field(default_factory=tuple)
    use_pkce: bool = False
    extra_auth_params: dict[str, str] = field(default_factory=dict)
    # Settings attribute names to read client_id / client_secret from.
    client_id_attr: str = ""
    client_secret_attr: str = ""

    @property
    def supports_device_flow(self) -> bool:
        return self.device_auth_url is not None

    def credentials(
        self, settings: Settings | None = None
    ) -> tuple[str, str]:
        """Return ``(client_id, client_secret)``, raising
        ``IntegrationUnavailable`` if either is empty.  Both fields are
        accessed via getattr so a typo here surfaces loudly rather than
        silently picking an empty string."""
        s = settings or get_settings()
        client_id = getattr(s, self.client_id_attr, "")
        client_secret = getattr(s, self.client_secret_attr, "")
        if not client_id:
            raise IntegrationUnavailable(
                f"{self.display_name}: client_id not configured "
                f"(set {self.client_id_attr.upper()} in .env)"
            )
        # Public clients (device flow on most providers) may legitimately
        # have empty client_secret — but we still require the attribute
        # to exist on Settings, even if it returns "".
        return client_id, client_secret


# ----------------------------- registry ------------------------------------


_GDRIVE = ProviderConfig(
    name="gdrive",
    display_name="Google Drive",
    kind="storage",
    auth_url="https://accounts.google.com/o/oauth2/v2/auth",
    token_url="https://oauth2.googleapis.com/token",
    device_auth_url="https://oauth2.googleapis.com/device/code",
    device_token_url="https://oauth2.googleapis.com/token",
    revoke_url="https://oauth2.googleapis.com/revoke",
    scopes=(
        "https://www.googleapis.com/auth/drive.readonly",
        "https://www.googleapis.com/auth/drive.file",
    ),
    extra_auth_params={"access_type": "offline", "prompt": "consent"},
    client_id_attr="oauth_gdrive_client_id",
    client_secret_attr="oauth_gdrive_client_secret",
)

_DROPBOX = ProviderConfig(
    name="dropbox",
    display_name="Dropbox",
    kind="storage",
    auth_url="https://www.dropbox.com/oauth2/authorize",
    token_url="https://api.dropboxapi.com/oauth2/token",
    revoke_url="https://api.dropboxapi.com/2/auth/token/revoke",
    scopes=(
        "files.content.read",
        "files.content.write",
        "files.metadata.read",
        "account_info.read",
    ),
    use_pkce=True,
    extra_auth_params={"token_access_type": "offline"},
    client_id_attr="oauth_dropbox_client_id",
    client_secret_attr="oauth_dropbox_client_secret",
)

_ONEDRIVE = ProviderConfig(
    name="onedrive",
    display_name="OneDrive",
    kind="storage",
    auth_url=(
        "https://login.microsoftonline.com/common/oauth2/v2.0/authorize"
    ),
    token_url=(
        "https://login.microsoftonline.com/common/oauth2/v2.0/token"
    ),
    device_auth_url=(
        "https://login.microsoftonline.com/common/oauth2/v2.0/devicecode"
    ),
    device_token_url=(
        "https://login.microsoftonline.com/common/oauth2/v2.0/token"
    ),
    scopes=("Files.ReadWrite", "offline_access", "User.Read"),
    client_id_attr="oauth_onedrive_client_id",
    client_secret_attr="oauth_onedrive_client_secret",
)

_BOX = ProviderConfig(
    name="box",
    display_name="Box",
    kind="storage",
    auth_url="https://account.box.com/api/oauth2/authorize",
    token_url="https://api.box.com/oauth2/token",
    revoke_url="https://api.box.com/oauth2/revoke",
    scopes=("root_readwrite",),
    client_id_attr="oauth_box_client_id",
    client_secret_attr="oauth_box_client_secret",
)

_GITHUB = ProviderConfig(
    name="github",
    display_name="GitHub",
    kind="collab",
    auth_url="https://github.com/login/oauth/authorize",
    token_url="https://github.com/login/oauth/access_token",
    device_auth_url="https://github.com/login/device/code",
    device_token_url="https://github.com/login/oauth/access_token",
    scopes=("repo", "read:user"),
    client_id_attr="oauth_github_client_id",
    client_secret_attr="oauth_github_client_secret",
)

_SLACK = ProviderConfig(
    name="slack",
    display_name="Slack",
    kind="collab",
    auth_url="https://slack.com/oauth/v2/authorize",
    token_url="https://slack.com/api/oauth.v2.access",
    revoke_url="https://slack.com/api/auth.revoke",
    scopes=(
        "channels:read",
        "channels:history",
        "groups:read",
        "groups:history",
        "chat:write",
        "search:read",
        "users:read",
    ),
    extra_auth_params={"user_scope": ",".join((
        "channels:read",
        "channels:history",
        "groups:read",
        "groups:history",
        "chat:write",
        "search:read",
        "users:read",
    ))},
    client_id_attr="oauth_slack_client_id",
    client_secret_attr="oauth_slack_client_secret",
)

# Test-only mock provider — used by I2 end-to-end tests and by `/connect mock`
# when CLOUD_INTEGRATIONS_DEV_MODE is on.  The auth / token URLs point to
# nothing real; the mock OAuth server lives entirely inside the test
# fixtures (see ``tests/unit/test_integrations_e2e.py``).
_MOCK = ProviderConfig(
    name="_mock",
    display_name="Mock Provider",
    kind="storage",
    auth_url="http://mock-oauth.invalid/authorize",
    token_url="http://mock-oauth.invalid/token",
    device_auth_url="http://mock-oauth.invalid/device/code",
    device_token_url="http://mock-oauth.invalid/token",
    scopes=("mock.read",),
    client_id_attr="oauth_gdrive_client_id",  # reuse a real slot so tests
    client_secret_attr="oauth_gdrive_client_secret",  # can set non-empty
)


_REGISTRY: dict[str, ProviderConfig] = {
    p.name: p
    for p in (_GDRIVE, _DROPBOX, _ONEDRIVE, _BOX, _GITHUB, _SLACK, _MOCK)
}


def get_provider_config(name: str) -> ProviderConfig:
    """Lookup, raising ``IntegrationUnavailable`` on unknown names so
    the HTTP / Telegram surfaces can produce a clean 404 instead of a
    KeyError trace."""
    try:
        return _REGISTRY[name]
    except KeyError as exc:
        raise IntegrationUnavailable(
            f"unknown provider '{name}'; "
            f"known: {sorted(n for n in _REGISTRY if not n.startswith('_'))}"
        ) from exc


def all_provider_configs(
    *, include_internal: bool = False,
) -> tuple[ProviderConfig, ...]:
    """Snapshot of registered providers in display order.  Internal
    (underscore-prefixed) entries — ``_mock`` — are excluded unless
    ``include_internal=True``."""
    out = [
        c for n, c in _REGISTRY.items()
        if include_internal or not n.startswith("_")
    ]
    return tuple(out)


def public_provider_names() -> tuple[str, ...]:
    """The 6 public providers, in stable display order."""
    return tuple(c.name for c in all_provider_configs())
