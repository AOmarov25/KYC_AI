"""Unit tests for ``kycai.integrations.tokens`` — Fernet wrapper.

Covers the encrypt→decrypt roundtrip, the rotation chain (active key
flips, previous key remains valid for decrypt), and the
missing-key error path that the bot surfaces as an unavailable
``/connect``.
"""

from __future__ import annotations

import pytest

from kycai.crypto.tokens import generate_key
from kycai.integrations.provider_base import IntegrationUnavailable
from kycai.integrations.tokens import (
    decrypt_refresh_token,
    encrypt_refresh_token,
    encryption_keys_from_settings,
)


class _Settings:
    """Stand-in matching the two fields the wrapper reads."""

    def __init__(
        self,
        *,
        token_encryption_key: str = "",
        token_encryption_keys: list[str] | None = None,
    ) -> None:
        self.token_encryption_key = token_encryption_key
        self.token_encryption_keys = list(token_encryption_keys or [])


# ----------------------------- happy path ----------------------------------


def test_encrypt_decrypt_roundtrip() -> None:
    settings = _Settings(token_encryption_key=generate_key().decode())
    plaintext = "1//06AbcDef-real-google-refresh-token-shape"
    ciphertext = encrypt_refresh_token(plaintext, settings=settings)  # type: ignore[arg-type]
    assert isinstance(ciphertext, bytes)
    assert ciphertext != plaintext.encode()
    recovered = decrypt_refresh_token(ciphertext, settings=settings)  # type: ignore[arg-type]
    assert recovered == plaintext


# ----------------------------- rotation chain ------------------------------


def test_rotation_chain_old_ciphertext_still_decrypts() -> None:
    """Encrypt with key A, then rotate so B is active and A is in the
    rotation list, and verify the old ciphertext still decrypts."""
    key_a = generate_key().decode()
    key_b = generate_key().decode()

    settings_old = _Settings(token_encryption_key=key_a)
    ciphertext = encrypt_refresh_token(
        "old-token", settings=settings_old  # type: ignore[arg-type]
    )

    settings_new = _Settings(
        token_encryption_key=key_b,
        token_encryption_keys=[key_a],
    )
    assert (
        decrypt_refresh_token(ciphertext, settings=settings_new)  # type: ignore[arg-type]
        == "old-token"
    )


def test_rotation_chain_fresh_writes_use_active_key() -> None:
    key_a = generate_key().decode()
    key_b = generate_key().decode()
    settings = _Settings(
        token_encryption_key=key_b,
        token_encryption_keys=[key_a],
    )
    ciphertext = encrypt_refresh_token(
        "new-token", settings=settings  # type: ignore[arg-type]
    )
    # Decrypts under the same combined settings…
    assert (
        decrypt_refresh_token(ciphertext, settings=settings)  # type: ignore[arg-type]
        == "new-token"
    )
    # …but a settings instance lacking key_b cannot recover it.
    only_a = _Settings(token_encryption_key=key_a)
    with pytest.raises(Exception):  # noqa: BLE001 — exact type is crypto-layer
        decrypt_refresh_token(ciphertext, settings=only_a)  # type: ignore[arg-type]


# ----------------------------- missing key ---------------------------------


def test_missing_key_raises_integration_unavailable() -> None:
    settings = _Settings()  # both fields empty
    with pytest.raises(IntegrationUnavailable):
        encryption_keys_from_settings(settings)  # type: ignore[arg-type]


def test_encrypt_without_key_raises() -> None:
    settings = _Settings()
    with pytest.raises(IntegrationUnavailable):
        encrypt_refresh_token("anything", settings=settings)  # type: ignore[arg-type]


def test_decrypt_without_key_raises() -> None:
    settings = _Settings()
    with pytest.raises(IntegrationUnavailable):
        decrypt_refresh_token(b"anything", settings=settings)  # type: ignore[arg-type]


# ----------------------------- key chain order -----------------------------


def test_key_chain_order_legacy_first() -> None:
    """``token_encryption_key`` is the legacy single-key slot; it MUST
    end up first in the chain so it stays the active key during a
    rotation that adds entries to ``token_encryption_keys``."""
    key_a = generate_key().decode()
    key_b = generate_key().decode()
    settings = _Settings(
        token_encryption_key=key_a,
        token_encryption_keys=[key_b],
    )
    active, rotation = encryption_keys_from_settings(settings)  # type: ignore[arg-type]
    assert active == key_a.encode()
    assert rotation == [key_b.encode()]


def test_key_chain_skips_empty_entries() -> None:
    key_a = generate_key().decode()
    settings = _Settings(
        token_encryption_key="",
        token_encryption_keys=[key_a, "", ""],
    )
    active, rotation = encryption_keys_from_settings(settings)  # type: ignore[arg-type]
    assert active == key_a.encode()
    assert rotation == []
