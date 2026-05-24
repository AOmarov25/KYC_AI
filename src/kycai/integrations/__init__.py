"""External cloud / collab integrations (Phase I1+).

Holds the provider-agnostic abstraction (``CloudIntegration``), the OAuth
state machine (``OAuthFlow``), the Fernet token wrapper, and the raw-SQL
repository over ``cloud_connections`` / ``cloud_ingest_subscriptions``.
Provider adapters (Drive / Dropbox / OneDrive / Box / GitHub / Slack)
land in I3-I6.

ORM additions to ``kycai.db.models`` are deliberately deferred until
``rename`` and ``feat/group-chats`` merge back into ``master``; see
``docs/plans/cloud-integrations.md`` §6 for the reasoning.
"""

from kycai.integrations.provider_base import (
    CloudFile,
    CloudIntegration,
    CloudUsage,
    IntegrationError,
    IntegrationUnavailable,
    ProviderKind,
)
from kycai.integrations.tokens import (
    decrypt_refresh_token,
    encrypt_refresh_token,
    encryption_keys_from_settings,
)

__all__ = [
    "CloudFile",
    "CloudIntegration",
    "CloudUsage",
    "IntegrationError",
    "IntegrationUnavailable",
    "ProviderKind",
    "decrypt_refresh_token",
    "encrypt_refresh_token",
    "encryption_keys_from_settings",
]
