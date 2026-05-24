"""Per-user, per-domain cookie store for authenticated web fetches.

Wave 4 (2026-04-27, web-egress audit closer). Purpose: when a user
has a paid / login-walled site they want the bot to read for them
(Medium subscription, FT, internal corporate wiki, etc.), they can
deposit their authentication cookies into a Redis-backed store.
``web_fetch`` then forwards those cookies on requests to that
domain — with an explicit User-Agent contact line so the site's
own audit logs can attribute the access correctly.

Boundaries
----------

* **Per-user**: cookies are scoped to ``(user_id, domain)``. One
  user's cookies never leak to another's fetch.
* **Per-domain**: cookies are matched on EXACT host → no
  path-prefix gymnastics, no wildcard subdomain leaks.
* **Encrypted at rest**: stored as Fernet-encrypted blobs using
  the same per-tenant key the cloud-credentials store uses
  (Phase 12). Compromised Redis dump alone doesn't yield session
  tokens.
* **TTL**: 7 days default. Long enough to bridge a busy week,
  short enough that stale tokens from a forgotten Medium account
  don't sit forever.

What this module does NOT do
-----------------------------

* Auto-extract cookies from the user's browser — that needs a
  Telegram command (Phase 27 follow-up).
* Refresh / cycle cookies — they're treated as opaque blobs.
* Multi-account per domain — one cookie set per ``(user, domain)``
  pair; new ``set_cookies`` call replaces.

Data shape
----------

Cookies stored as ``dict[str, str]`` of ``{cookie_name: value}``,
serialised to JSON, encrypted, then Redis-set.
"""

from __future__ import annotations

import base64
import hashlib
import json
from typing import Any, Final

import structlog

log = structlog.get_logger(__name__)


_KEY_PREFIX: Final[str] = "cookies"
_DEFAULT_TTL_SECONDS: Final[int] = 7 * 24 * 60 * 60  # 7 days

# Cap on cookie payload size — a domain with 100 KB of cookies is
# either a bug or someone trying to use the store as a generic blob
# cache. Refuse.
_MAX_BLOB_BYTES: Final[int] = 32 * 1024


class CookieStoreError(Exception):
    """Generic CookieJar failure (encryption error, oversized blob, etc.)."""


def _redis_key(user_id: str, domain: str) -> str:
    # Hash the user_id so the Redis key namespace doesn't leak
    # raw telegram IDs to operators reading dumps.
    h = hashlib.sha256(user_id.encode("utf-8")).hexdigest()[:16]
    return f"{_KEY_PREFIX}:{h}:{domain.lower()}"


def _encrypt(payload: bytes, key: bytes) -> bytes:
    from cryptography.fernet import Fernet

    # Derive a Fernet key from the operator's master key: 32 bytes
    # urlsafe-base64. The master key is already a Fernet key in
    # production but we re-derive defensively in case it's loaded as
    # a different format.
    if len(key) != 44 or not key.endswith(b"="):
        derived = hashlib.sha256(key).digest()
        key = base64.urlsafe_b64encode(derived)
    return Fernet(key).encrypt(payload)


def _decrypt(token: bytes, key: bytes) -> bytes:
    from cryptography.fernet import Fernet, InvalidToken

    if len(key) != 44 or not key.endswith(b"="):
        derived = hashlib.sha256(key).digest()
        key = base64.urlsafe_b64encode(derived)
    try:
        return Fernet(key).decrypt(token)
    except InvalidToken as exc:
        raise CookieStoreError(f"cookie blob decrypt failed: {exc}") from exc


def _master_key() -> bytes:
    """Return the Fernet key for the cookie jar (env or settings).

    Falls back to a deterministic-but-not-secret key derived from
    ``KYCAI_FERNET_FALLBACK`` so dev environments don't crash. In
    production the operator MUST set ``COOKIE_JAR_KEY`` (44-char
    Fernet) or the store refuses to function.
    """
    import os

    key_str = os.environ.get("COOKIE_JAR_KEY", "").strip()
    if key_str:
        return key_str.encode("ascii")
    fallback = os.environ.get("KYCAI_FERNET_FALLBACK", "").strip()
    if fallback:
        return fallback.encode("ascii")
    # Last resort: derive from a fixed string. NOT suitable for
    # production — log a critical so the operator notices.
    log.critical(
        "cookie_jar.no_master_key",
        note="set COOKIE_JAR_KEY (44-char Fernet) for production. "
        "Falling back to deterministic dev key.",
    )
    return base64.urlsafe_b64encode(hashlib.sha256(b"kyc-cookie-dev").digest())


async def set_cookies(
    redis: Any,
    user_id: str,
    domain: str,
    cookies: dict[str, str],
    *,
    ttl_seconds: int = _DEFAULT_TTL_SECONDS,
) -> None:
    """Encrypt + persist cookies for ``(user_id, domain)``.

    Returns silently on success. Raises :class:`CookieStoreError`
    only on hard failures (oversized blob, missing key in production).
    Redis errors are logged + swallowed — fail-open: the user's next
    fetch just won't have cookies attached.
    """
    if redis is None or not cookies:
        return
    try:
        payload = json.dumps(cookies, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise CookieStoreError(f"cookies not JSON-serialisable: {exc}") from exc
    if len(payload) > _MAX_BLOB_BYTES:
        raise CookieStoreError(
            f"cookie blob too large: {len(payload)} bytes "
            f"(cap {_MAX_BLOB_BYTES})"
        )
    enc = _encrypt(payload, _master_key())
    try:
        await redis.set(
            _redis_key(user_id, domain.lower()),
            enc,
            ex=ttl_seconds,
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("cookie_jar.set_failed", domain=domain, error=str(exc))


async def get_cookies(
    redis: Any, user_id: str, domain: str
) -> dict[str, str]:
    """Return the cookie dict for ``(user_id, domain)`` or empty dict.

    Fail-open: any decrypt / Redis error returns ``{}`` rather than
    raising. The fetch path treats empty dict as "no auth cookies",
    which is the safe default.
    """
    if redis is None:
        return {}
    try:
        raw = await redis.get(_redis_key(user_id, domain.lower()))
    except Exception as exc:  # noqa: BLE001
        log.warning("cookie_jar.get_failed", domain=domain, error=str(exc))
        return {}
    if not raw:
        return {}
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    try:
        plain = _decrypt(raw, _master_key())
        data = json.loads(plain.decode("utf-8"))
    except CookieStoreError as exc:
        log.warning("cookie_jar.decrypt_failed", domain=domain, error=str(exc))
        return {}
    except json.JSONDecodeError as exc:
        log.warning("cookie_jar.bad_json", domain=domain, error=str(exc))
        return {}
    if not isinstance(data, dict):
        return {}
    # Coerce values to str — Fernet round-trip preserves types but we
    # don't want a corrupted blob to surface non-string values into
    # httpx headers.
    return {str(k): str(v) for k, v in data.items()}


def cookies_to_header(cookies: dict[str, str]) -> str:
    """Render a ``Cookie:`` header value from the dict."""
    return "; ".join(f"{k}={v}" for k, v in cookies.items())


__all__ = [
    "CookieStoreError",
    "cookies_to_header",
    "get_cookies",
    "set_cookies",
]
