"""OAuth state-machine — provider-agnostic state token store.

I1 scope: state-machine ONLY.  Real provider HTTP exchanges (Drive,
Dropbox, …) land in I2/I3 on top of this module.  Keeping the network
side out of I1 keeps the state machine deterministically testable with
``FakeRedis`` and no mocked HTTP at all.

What it does:

* Issues a single-use ``state`` token at the start of an OAuth flow,
  scoped to ``(user_tid, provider, intent)``, with optional PKCE
  ``code_verifier``.
* Stores it in Redis under ``oauth:state:<token>`` with a 10-minute TTL.
* On consume, atomically reads-and-deletes so a captured/leaked state
  cannot be replayed — even if the provider double-fires the callback.

Error model: every failure is a typed exception so the calling
HTTP-callback handler can map cleanly to a 4xx with a user-visible
reason ("link expired", "already used", "tampered") without leaking
internals.
"""

from __future__ import annotations

import json
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from redis.asyncio import Redis

from kycai.integrations.provider_base import IntegrationError


# ----------------------------- constants -----------------------------------


STATE_TTL_SECONDS = 600  # 10 min — covers slow human + browser hop
STATE_KEY_PREFIX = "oauth:state:"
STATE_TOKEN_BYTES = 24  # → 32-char urlsafe string


# ----------------------------- exceptions ----------------------------------


class OAuthStateError(IntegrationError):
    """Base for state-machine failures."""


class OAuthStateExpired(OAuthStateError):
    """State token wasn't found in Redis — either it expired (>10 min)
    or it was already consumed once and atomically deleted."""


class OAuthStateInvalid(OAuthStateError):
    """State payload was found but doesn't match the expected provider
    (caller passed ``state`` from a different provider's callback) — a
    cross-provider replay attempt or a simple bug."""


# ----------------------------- value object --------------------------------


@dataclass(frozen=True)
class StateRecord:
    """The full payload behind a state token.  Returned by
    ``consume_state`` after the Redis row has already been deleted, so
    the caller is free to use ``code_verifier`` for token exchange
    without worrying about leakage."""

    token: str
    user_tid: int
    provider: str
    intent: str  # 'connect' | 'reconnect' | 'scope_upgrade'
    created_at: datetime
    code_verifier: str | None = None


# ----------------------------- flow ----------------------------------------


class OAuthFlow:
    """State-machine for OAuth ``state`` tokens, Redis-backed."""

    def __init__(self, redis: Redis, *, ttl_seconds: int = STATE_TTL_SECONDS):
        self._redis = redis
        self._ttl = ttl_seconds

    # ---- creation --------------------------------------------------------

    async def create_state(
        self,
        *,
        user_tid: int,
        provider: str,
        intent: str = "connect",
        code_verifier: str | None = None,
    ) -> str:
        """Issue a fresh state token, persist it, return it.

        Caller forwards ``state`` to the provider as part of the
        authorize URL.  For PKCE providers (Dropbox in particular) the
        caller also generates a ``code_verifier`` here and sends the
        ``code_challenge`` (derived) to the provider.
        """
        token = secrets.token_urlsafe(STATE_TOKEN_BYTES)
        record = {
            "token": token,
            "user_tid": int(user_tid),
            "provider": provider,
            "intent": intent,
            "created_at": datetime.now(UTC).isoformat(),
            "code_verifier": code_verifier,
        }
        await self._redis.set(
            STATE_KEY_PREFIX + token,
            json.dumps(record, separators=(",", ":")),
            ex=self._ttl,
        )
        return token

    # ---- consumption -----------------------------------------------------

    async def consume_state(
        self, token: str, *, expected_provider: str | None = None
    ) -> StateRecord:
        """Atomically fetch-and-delete a state token.

        Returns the full ``StateRecord``.  Raises ``OAuthStateExpired``
        if not found (expired or already consumed).  Raises
        ``OAuthStateInvalid`` if ``expected_provider`` is given and
        doesn't match the stored provider.
        """
        if not token:
            raise OAuthStateExpired("empty state token")

        key = STATE_KEY_PREFIX + token

        # Atomic GETDEL — single-use guarantee even under concurrent
        # callbacks.  Falls back to GET+DEL pipeline for older Redis
        # builds that lack GETDEL (servers <6.2).
        raw = await self._getdel(key)
        if raw is None:
            raise OAuthStateExpired(
                "state token not found (expired or already used)"
            )

        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise OAuthStateInvalid(
                "state payload corrupted"
            ) from exc

        if expected_provider and payload.get("provider") != expected_provider:
            raise OAuthStateInvalid(
                f"state provider mismatch: stored={payload.get('provider')!r}"
                f" expected={expected_provider!r}"
            )

        return StateRecord(
            token=payload["token"],
            user_tid=int(payload["user_tid"]),
            provider=payload["provider"],
            intent=payload["intent"],
            created_at=datetime.fromisoformat(payload["created_at"]),
            code_verifier=payload.get("code_verifier"),
        )

    # ---- diagnostics -----------------------------------------------------

    async def peek_state(self, token: str) -> StateRecord | None:
        """Non-destructive lookup.  Returns ``None`` if not present.
        Use for admin / debug surfaces only — never on the hot OAuth
        path, since it doesn't enforce single-use."""
        if not token:
            return None
        raw = await self._redis.get(STATE_KEY_PREFIX + token)
        if raw is None:
            return None
        payload = json.loads(raw)
        return StateRecord(
            token=payload["token"],
            user_tid=int(payload["user_tid"]),
            provider=payload["provider"],
            intent=payload["intent"],
            created_at=datetime.fromisoformat(payload["created_at"]),
            code_verifier=payload.get("code_verifier"),
        )

    async def time_left(self, token: str) -> timedelta | None:
        """Remaining TTL on a state token, or ``None`` if not present."""
        ttl = await self._redis.ttl(STATE_KEY_PREFIX + token)
        if ttl is None or ttl < 0:
            return None
        return timedelta(seconds=int(ttl))

    # ---- internals -------------------------------------------------------

    async def _getdel(self, key: str) -> str | None:
        """Atomic GETDEL with a GET+DEL fallback for older clients."""
        getdel = getattr(self._redis, "getdel", None)
        if callable(getdel):
            return await getdel(key)
        # Fallback path — non-atomic but acceptable for the fake-redis
        # test backend that doesn't yet implement GETDEL.
        async with self._redis.pipeline(transaction=True) as pipe:  # type: ignore[attr-defined]
            pipe.get(key)
            pipe.delete(key)
            result = await pipe.execute()
        return result[0] if result else None
