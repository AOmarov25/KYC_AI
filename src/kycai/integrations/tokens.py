"""Fernet wrapper for OAuth refresh-token storage.

Thin convenience layer over ``kycai.crypto.tokens.encrypt_token`` /
``decrypt_token`` that:

* Returns / accepts ``bytes`` to match the ``LargeBinary``
  ``refresh_token_enc`` column type in migration ``0031_cloud_integrations``.
* Pulls the active key + rotation chain from
  ``kycai.config.settings.Settings`` so callers don't re-derive it
  themselves on every call.
* Surfaces a typed error when keys are missing rather than the
  ``ValueError("no usable encryption key")`` that the crypto layer
  raises — the integrations surface needs a recoverable signal so the
  bot can hint at config rather than 500.

The crypto layer itself is unchanged.  This module deliberately holds
no Fernet logic of its own; it's a parameter-shape adapter.
"""

from __future__ import annotations

from kycai.config.settings import Settings, get_settings
from kycai.crypto.tokens import decrypt_token, encrypt_token
from kycai.integrations.provider_base import IntegrationUnavailable


def encryption_keys_from_settings(
    settings: Settings | None = None,
) -> tuple[bytes, list[bytes]]:
    """Return ``(active_key, rotation_keys)`` from settings.

    Mirrors the chain that ``vault_store`` / ``cloud.provisioning``
    already build out of ``token_encryption_key`` (single legacy) +
    ``token_encryption_keys`` (rotation list).  The active key is the
    first entry of the combined chain; the rest are decryption-only.
    """
    s = settings or get_settings()
    chain: list[bytes] = [k.encode() for k in s.token_encryption_keys if k]
    if s.token_encryption_key:
        chain.insert(0, s.token_encryption_key.encode())
    if not chain:
        raise IntegrationUnavailable(
            "token_encryption_key is not configured — "
            "cloud integrations cannot store refresh tokens"
        )
    active = chain[0]
    rotation = chain[1:]
    return active, rotation


def encrypt_refresh_token(
    plaintext: str, *, settings: Settings | None = None
) -> bytes:
    """Encrypt an OAuth refresh token for ``refresh_token_enc`` storage."""
    active, _ = encryption_keys_from_settings(settings)
    return encrypt_token(plaintext, active)


def decrypt_refresh_token(
    ciphertext: bytes, *, settings: Settings | None = None
) -> str:
    """Decrypt an OAuth refresh token, walking the rotation chain on
    failure.  Raises ``IntegrationUnavailable`` if no key configured."""
    active, rotation = encryption_keys_from_settings(settings)
    return decrypt_token(
        ciphertext, active, decryption_keys=rotation or None
    )
