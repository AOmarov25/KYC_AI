"""Unit tests for the API-key primitives (Phase 11A Commit 3)."""

from __future__ import annotations

import hashlib

from kycai.api.api_keys import (
    KEY_DISPLAY_PREFIX_LENGTH,
    KEY_PREFIX,
    KEY_RANDOM_LENGTH,
    generate_api_key,
    hash_api_key,
    is_api_key_format,
)


def test_generate_key_has_brand_prefix():
    full, prefix, digest = generate_api_key()
    assert full.startswith(KEY_PREFIX)


def test_generate_key_random_part_length():
    full, _, _ = generate_api_key()
    random_part = full[len(KEY_PREFIX):]
    assert len(random_part) == KEY_RANDOM_LENGTH


def test_generate_key_display_prefix_truncation():
    full, prefix, _ = generate_api_key()
    assert len(prefix) == KEY_DISPLAY_PREFIX_LENGTH
    assert prefix == full[:KEY_DISPLAY_PREFIX_LENGTH]
    assert prefix.startswith(KEY_PREFIX)


def test_generate_key_hash_is_sha256_of_full_key():
    full, _, digest = generate_api_key()
    expected = hashlib.sha256(full.encode("utf-8")).hexdigest()
    assert digest == expected
    assert len(digest) == 64  # SHA-256 hex


def test_generate_key_uniqueness():
    """Regenerating the key should produce different secrets and hashes."""
    seen_keys: set[str] = set()
    seen_hashes: set[str] = set()
    for _ in range(50):
        full, _, digest = generate_api_key()
        assert full not in seen_keys
        assert digest not in seen_hashes
        seen_keys.add(full)
        seen_hashes.add(digest)


def test_hash_api_key_is_deterministic():
    k = "ck_live_abcdef1234567890"
    assert hash_api_key(k) == hash_api_key(k)


def test_hash_api_key_differs_per_input():
    assert hash_api_key("ck_live_a") != hash_api_key("ck_live_b")


def test_is_api_key_format_accepts_ck_live():
    assert is_api_key_format("ck_live_abcdef1234567890")


def test_is_api_key_format_rejects_jwt():
    jwt_like = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig"
    assert not is_api_key_format(jwt_like)


def test_is_api_key_format_rejects_empty_or_other():
    assert not is_api_key_format("")
    assert not is_api_key_format("bearer xxx")
    assert not is_api_key_format("ck_test_foo")
