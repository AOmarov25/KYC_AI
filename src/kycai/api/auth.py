"""Enterprise API authentication helpers (JWT HS256 + API keys).

This module provides strict bearer-token validation for public API
routes. The sync :func:`require_api_auth` continues to handle JWT and
static-token paths for the existing ``/api/referrals``,
``/api/billing`` and ``/api/zeroclaw`` routers. Phase 11A adds an
async :func:`require_api_auth_async` that dispatches on the bearer's
shape: ``ck_live_...`` secrets flow through the API-key path
(DB-backed lookup), everything else falls through to the JWT path
(inlined from the sync implementation to preserve behaviour 1:1).
"""

from __future__ import annotations

import base64
import hmac
import json
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kycai.api.api_keys import hash_api_key, is_api_key_format
from kycai.config import get_settings
from kycai.db.models import User, UserApiKey


class AuthError(Exception):
    """Structured auth failure raised from the async API-key path.

    Carries a machine-readable ``code`` (e.g. ``invalid_api_key``) and a
    HTTP ``status_code`` so the FastAPI exception handler added in
    Commit 5 can translate to a uniform error envelope.

    The sync JWT path intentionally still raises :class:`HTTPException`
    because the existing routers were built around that and the Phase
    11C tech-debt pass will consolidate the two later.
    """

    def __init__(self, code: str, status_code: int, message: str | None = None) -> None:
        self.code = code
        self.status_code = status_code
        self.message = message or code.replace("_", " ")
        super().__init__(self.message)


@dataclass(slots=True)
class AuthContext:
    """Validated API auth context.

    ``user_tid``/``scopes``/``jti`` are populated by both paths. The
    API-key path additionally resolves the authenticated user at auth
    time, so ``user_id`` and ``api_key_id`` surface the DB row ids
    downstream handlers can rely on without a second lookup.
    """

    user_tid: int
    scopes: set[str]
    jti: str
    auth_method: str = "jwt"
    user_id: uuid.UUID | None = None
    api_key_id: uuid.UUID | None = None


def _b64url_decode(raw: str) -> bytes:
    pad = "=" * (-len(raw) % 4)
    return base64.urlsafe_b64decode((raw + pad).encode("ascii"))


def _parse_bearer_token(authorization: str | None) -> str:
    if not authorization:
        raise HTTPException(status_code=401, detail="missing bearer token")
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(status_code=401, detail="invalid bearer token")
    return token


def _verify_hs256(token: str, secret: str) -> dict[str, Any]:
    try:
        head_b64, payload_b64, sig_b64 = token.split(".")
    except ValueError as exc:
        raise HTTPException(status_code=401, detail="malformed jwt") from exc

    signing_input = f"{head_b64}.{payload_b64}".encode("ascii")
    expected_sig = hmac.new(secret.encode("utf-8"), signing_input, sha256).digest()
    actual_sig = _b64url_decode(sig_b64)
    if not hmac.compare_digest(expected_sig, actual_sig):
        raise HTTPException(status_code=401, detail="invalid jwt signature")

    try:
        header = json.loads(_b64url_decode(head_b64).decode("utf-8"))
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
        raise HTTPException(status_code=401, detail="invalid jwt payload") from exc

    if header.get("alg") != "HS256":
        raise HTTPException(status_code=401, detail="unsupported jwt algorithm")
    if not isinstance(payload, dict):
        raise HTTPException(status_code=401, detail="invalid jwt claims")
    return payload


def _require_scopes(scopes: set[str], required_scopes: set[str]) -> None:
    if required_scopes and scopes.isdisjoint(required_scopes):
        raise HTTPException(status_code=403, detail="insufficient scope")


def require_api_auth(
    authorization: str | None,
    *,
    required_scopes: set[str] | None = None,
) -> AuthContext:
    """Validate API bearer token and return authenticated user context."""
    settings = get_settings()
    req = required_scopes or set()

    if settings.api_auth_mode != "jwt":
        token = _parse_bearer_token(authorization)
        if not settings.api_auth_token:
            raise HTTPException(status_code=503, detail="api auth is not configured")
        if not hmac.compare_digest(token, settings.api_auth_token):
            raise HTTPException(status_code=401, detail="unauthorized")
        scopes = {"zeroclaw:read", "zeroclaw:write", "billing:read", "billing:write", "ops:read"}
        _require_scopes(scopes, req)
        return AuthContext(user_tid=0, scopes=scopes, jti="static-mode")

    if not settings.api_jwt_secret:
        raise HTTPException(status_code=503, detail="api jwt auth is not configured")

    token = _parse_bearer_token(authorization)
    claims = _verify_hs256(token, settings.api_jwt_secret)

    now = int(time.time())
    leeway = settings.api_jwt_leeway_s

    exp = claims.get("exp")
    if not isinstance(exp, int) or exp + leeway < now:
        raise HTTPException(status_code=401, detail="jwt expired")

    nbf = claims.get("nbf")
    if isinstance(nbf, int) and nbf - leeway > now:
        raise HTTPException(status_code=401, detail="jwt not active yet")

    if settings.api_jwt_issuer and claims.get("iss") != settings.api_jwt_issuer:
        raise HTTPException(status_code=401, detail="invalid jwt issuer")
    if settings.api_jwt_audience and claims.get("aud") != settings.api_jwt_audience:
        raise HTTPException(status_code=401, detail="invalid jwt audience")

    tid = claims.get("sub_tid")
    if not isinstance(tid, int) or tid <= 0:
        raise HTTPException(status_code=401, detail="invalid jwt subject")

    jti = claims.get("jti")
    if not isinstance(jti, str) or not jti.strip():
        raise HTTPException(status_code=401, detail="missing jwt id")

    raw_scope = claims.get("scope", "")
    scopes = set(raw_scope.split()) if isinstance(raw_scope, str) else set()
    _require_scopes(scopes, req)

    return AuthContext(user_tid=tid, scopes=scopes, jti=jti, auth_method="jwt")


# ── Phase 11A: async auth with API-key support ───────────────────────────────

# Scopes that belong to JWT only. An API key that somehow carries one of
# these must still be rejected: the key's own scope list is the source of
# truth but this belt-and-braces check defends against a future migration
# that accidentally writes an ``ops:*`` scope to a user_api_keys row.
_JWT_ONLY_SCOPE_PREFIXES: tuple[str, ...] = ("ops:",)


async def authenticate_api_key(
    token: str,
    *,
    session: AsyncSession,
    required_scopes: set[str] | None = None,
) -> AuthContext:
    """Validate a ``ck_live_...`` bearer and return an AuthContext.

    Raises :class:`AuthError` on any validation failure. The DB lookup
    is a single statement filtered by hash (unique index) and
    ``revoked_at IS NULL``; expiry and scope checks run in Python.
    """
    key_hash = hash_api_key(token)

    stmt = (
        select(UserApiKey, User)
        .join(User, UserApiKey.user_id == User.id)
        .where(
            UserApiKey.key_hash == key_hash,
            UserApiKey.revoked_at.is_(None),
        )
    )
    row = (await session.execute(stmt)).first()
    if row is None:
        raise AuthError("invalid_api_key", 401)

    api_key: UserApiKey = row[0]
    user: User = row[1]

    now = datetime.now(timezone.utc)
    if api_key.is_expired(now):
        raise AuthError("api_key_expired", 401)

    key_scopes = set(api_key.scopes or [])
    # Defensive: reject keys that somehow acquired a JWT-only scope.
    for scope in key_scopes:
        if any(scope.startswith(p) for p in _JWT_ONLY_SCOPE_PREFIXES):
            raise AuthError("insufficient_scope", 403)

    req = required_scopes or set()
    if req and not req.issubset(key_scopes):
        raise AuthError("insufficient_scope", 403)

    # last_used_at bookkeeping — write on every authenticated request.
    # Volume is bounded by the per-tier rate limit, so this is fine in
    # the hot path for now. Batch/throttle later if profiling demands.
    api_key.last_used_at = now
    await session.commit()

    return AuthContext(
        user_tid=int(user.telegram_id) if user.telegram_id is not None else 0,
        scopes=key_scopes,
        jti=f"api-key:{api_key.id}",
        auth_method="api_key",
        user_id=user.id,
        api_key_id=api_key.id,
    )


async def require_api_auth_async(
    authorization: str | None,
    *,
    session: AsyncSession,
    required_scopes: set[str] | None = None,
) -> AuthContext:
    """Async bearer-auth dispatcher (Phase 11A).

    * ``ck_live_...`` → :func:`authenticate_api_key` (DB-backed).
    * everything else → the sync JWT path, reused verbatim so existing
      behaviour is preserved byte-for-byte.

    Raises :class:`AuthError` on API-key failure and :class:`HTTPException`
    on JWT failure; the HTTP adapter in Commit 5 handles both.
    """
    token = _parse_bearer_token(authorization)
    if is_api_key_format(token):
        return await authenticate_api_key(
            token, session=session, required_scopes=required_scopes
        )
    # Delegate to the sync JWT/static-token code path; it re-parses the
    # bearer which is a trivial overhead for the safety of zero-change
    # behaviour on the existing routers.
    return require_api_auth(authorization, required_scopes=required_scopes)
