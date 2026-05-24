"""Public API key primitives (Phase 11A).

The ``ck_live_{32 url-safe chars}`` format is Stripe-style: a fixed
brand prefix so the format is recognisable, followed by 32 random
base62-ish characters (``secrets.token_urlsafe`` → truncated). The
first 12 chars (``ck_live_abcd``) are cached on the row for UI display
("which key did I create?") without exposing the rest.

Storage rule: the plaintext ``ck_live_...`` string is shown to the
user once at creation and never stored. Only its SHA-256 digest lives
in ``user_api_keys.key_hash``.

Format detection is the seam between the JWT auth path (compact JSON
token, three ``.``-separated base64 parts) and the API-key auth path
(starts with ``ck_live_``). ``is_api_key_format`` is exported so the
dispatching wrapper in :mod:`kycai.api.auth` can branch without
catching exceptions from the JWT validator.
"""

from __future__ import annotations

import hashlib
import secrets

KEY_PREFIX: str = "ck_live_"
KEY_RANDOM_LENGTH: int = 32
KEY_DISPLAY_PREFIX_LENGTH: int = 12  # "ck_live_abcd"


def generate_api_key() -> tuple[str, str, str]:
    """Generate a new API key.

    Returns
    -------
    (full_key, display_prefix, key_hash)
        * ``full_key`` — the ``ck_live_...`` secret to hand to the user once.
        * ``display_prefix`` — first 12 chars for UI display.
        * ``key_hash`` — SHA-256 hex digest to persist.
    """
    # token_urlsafe returns ceil(n * 4 / 3) chars of base64url; request
    # enough bytes that the truncation never runs short.
    random_part = secrets.token_urlsafe(KEY_RANDOM_LENGTH)[:KEY_RANDOM_LENGTH]
    full_key = f"{KEY_PREFIX}{random_part}"
    display_prefix = full_key[:KEY_DISPLAY_PREFIX_LENGTH]
    key_hash = hash_api_key(full_key)
    return full_key, display_prefix, key_hash


def hash_api_key(full_key: str) -> str:
    """Return the SHA-256 hex digest of *full_key*."""
    return hashlib.sha256(full_key.encode("utf-8")).hexdigest()


def is_api_key_format(token: str) -> bool:
    """Whether the bearer *token* looks like a Phase 11 API key."""
    return bool(token) and token.startswith(KEY_PREFIX)
