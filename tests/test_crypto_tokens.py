"""Unit tests for token encryption envelopes."""

from __future__ import annotations

import base64
import os

import pytest

from kycai.crypto.tokens import decrypt_token, encrypt_token, generate_key, rotate_token


def _legacy_key() -> bytes:
    return base64.urlsafe_b64encode(os.urandom(32))


def test_generate_key_returns_hybrid_descriptor_bytes() -> None:
    key = generate_key()
    assert isinstance(key, bytes)
    assert key.startswith(b"hybrid-key-v2:")


def test_encrypt_decrypt_roundtrip_hybrid() -> None:
    key = generate_key()
    token = "123456789:AABBccDDeeFFggHHiiJJkkLLmm"
    encrypted = encrypt_token(token, key)
    assert encrypted != token.encode()
    assert encrypted.startswith(b"hybrid-v2:")
    decrypted = decrypt_token(encrypted, key)
    assert decrypted == token


def test_legacy_v1_roundtrip_backward_compatible() -> None:
    key = _legacy_key()
    token = "legacy-token"
    encrypted = encrypt_token(token, key)
    assert encrypted.startswith(b"pqc-v1:")
    assert decrypt_token(encrypted, key) == token


def test_decrypt_with_wrong_key_fails() -> None:
    key1 = generate_key()
    key2 = generate_key()
    token = "123456789:AABBccDDeeFF"
    encrypted = encrypt_token(token, key1)
    with pytest.raises(Exception):
        decrypt_token(encrypted, key2)


def test_rotation_rewraps_with_active_key() -> None:
    old_key = generate_key()
    new_key = generate_key()
    encrypted_old = encrypt_token("test-token", old_key)

    rewrapped = rotate_token(encrypted_old, new_key, [old_key])
    assert decrypt_token(rewrapped, new_key, decryption_keys=[old_key]) == "test-token"
