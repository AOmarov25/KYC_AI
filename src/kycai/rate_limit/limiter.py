"""Redis-backed rate limiter for RPM, RPD, and TPD limits.

Telegram key schema
-------------------
rate:rpm:{tid}   — request counter, TTL 60 s
rate:rpd:{tid}   — daily request counter, TTL 86400 s
rate:tpd:{tid}   — token counter,   TTL 86400 s

Phase 11A — Public API (``/api/v1``) key schema
-----------------------------------------------
vault_api:rpm:{sub_type}:{sub_id}:{minute_epoch}   — fixed-window rpm
vault_api:rpd:{sub_type}:{sub_id}:{day_epoch}      — fixed-window rpd
vault_api:tpd:{sub_type}:{sub_id}:{day_epoch}      — token budget (rpd-aligned)
vault_api:burst:{sub_type}:{sub_id}                 — sliding 10-second burst guard (ZSET)

``sub_type`` is ``tid`` (JWT auth → Telegram ID) or ``key`` (API-key auth
→ user_api_keys.id). The namespaces never collide with the Telegram
``rate:*`` keys above, so a user can burn their chat quota and still
have full vault_api budget.
"""

from __future__ import annotations

import time
from typing import Any

from kycai.config.settings import get_settings
from kycai.config.plans import get_plan, get_vault_api_limits

_RPM_TTL: int = 60
_RPD_TTL: int = 86_400
_TPD_TTL: int = 86_400

# Public-API counters live one tier up: hour/day/burst — TTLs add jitter
# so clock-edge expiries don't bunch up on real Redis.
_VAULT_API_RPM_TTL: int = 90
_VAULT_API_RPD_TTL: int = 90_000
_VAULT_API_TPD_TTL: int = 90_000
_VAULT_API_BURST_TTL: int = 20
_VAULT_API_BURST_WINDOW_S: int = 10


class RateLimitError(Exception):
    """Raised when a user exceeds their plan rate limit.

    Backwards-compatible: the legacy Telegram path constructs this with a
    single message string and callers inspect ``str(exc)``. Phase 11A
    adds optional structured fields (``limit_type``, ``limit_value``,
    ``retry_after``) so the HTTP adapter can emit ``429 + Retry-After``
    with a machine-readable error envelope. Both forms coexist.
    """

    def __init__(
        self,
        *args: Any,
        limit_type: str | None = None,
        limit_value: int | None = None,
        retry_after: int | None = None,
    ) -> None:
        super().__init__(*args)
        self.limit_type = limit_type
        self.limit_value = limit_value
        self.retry_after = retry_after


# ── helpers ───────────────────────────────────────────────────────────────────


async def _incrby_with_ttl(redis: Any, key: str, amount: int, ttl: int) -> int:
    """Increment *key* by *amount*; set TTL on first write. Returns new value."""
    val: int = await redis.incrby(key, amount)
    if val == amount:  # key was just created
        await redis.expire(key, ttl)
    return val


def _cfg(plan: str) -> dict[str, int]:
    cfg = dict(get_plan(plan))
    s = get_settings()
    if plan == "free":
        cfg["rpm"] = s.rate_rpm_free
        cfg["rpd"] = s.rate_rpd_free
        cfg["tpd"] = s.rate_tpd_free
    elif plan == "pro":
        cfg["rpm"] = s.rate_rpm_pro
        cfg["rpd"] = s.rate_rpd_pro
        cfg["tpd"] = s.rate_tpd_pro
    return cfg


# ── public API ────────────────────────────────────────────────────────────────


async def check_request_limit(
    redis: Any,
    tid: int,
    plan: str,
    cost: int = 1,
) -> None:
    """Raise RateLimitError if the per-minute request quota is exceeded.

    Uses optimistic incr: increments first, then checks. On violation the
    counter is not decremented (slightly generous; avoids extra round-trip).
    """
    cfg = _cfg(plan)
    limit: int = cfg["rpm"]
    if limit <= 0:  # unlimited (enterprise / zeroclaw)
        return
    key = f"rate:rpm:{tid}"

    val = await _incrby_with_ttl(redis, key, cost, _RPM_TTL)
    if val > limit:
        ttl = await redis.ttl(key)
        raise RateLimitError(
            f"Превышен лимит запросов: {val - cost}/{limit} rpm. Сброс через {ttl} с."
        )


async def check_token_limit(
    redis: Any,
    tid: int,
    plan: str,
    tokens: int,
) -> None:
    """Raise RateLimitError if the daily token quota would be exceeded."""
    cfg = _cfg(plan)
    limit: int = cfg["tpd"]
    if limit <= 0:  # unlimited (enterprise / zeroclaw)
        return
    key = f"rate:tpd:{tid}"

    val = await _incrby_with_ttl(redis, key, tokens, _TPD_TTL)
    if val > limit:
        ttl = await redis.ttl(key)
        raise RateLimitError(
            f"Превышен дневной лимит токенов: {val}/{limit:,}. "
            f"Сброс через {ttl // 3600} ч {(ttl % 3600) // 60} мин."
        )


async def check_daily_limit(
    redis: Any,
    tid: int,
    plan: str,
    cost: int = 1,
) -> None:
    """Raise RateLimitError if the daily request quota is exceeded."""
    cfg = _cfg(plan)
    limit: int = cfg.get("rpd", 0)
    if limit == 0:  # unlimited
        return
    key = f"rate:rpd:{tid}"
    val = await _incrby_with_ttl(redis, key, cost, _RPD_TTL)
    if val > limit:
        ttl = await redis.ttl(key)
        raise RateLimitError(
            f"Превышен дневной лимит запросов: {val - cost}/{limit}. "
            f"Сброс через {ttl // 3600} ч {(ttl % 3600) // 60} мин."
        )


async def get_usage(redis: Any, tid: int) -> dict[str, int]:
    """Return current RPM, RPD, and TPD counters + TTL remaining for *tid*."""
    rpm_raw = await redis.get(f"rate:rpm:{tid}")
    rpd_raw = await redis.get(f"rate:rpd:{tid}")
    tpd_raw = await redis.get(f"rate:tpd:{tid}")
    rpm_ttl = await redis.ttl(f"rate:rpm:{tid}")
    rpd_ttl = await redis.ttl(f"rate:rpd:{tid}")
    tpd_ttl = await redis.ttl(f"rate:tpd:{tid}")

    return {
        "rpm": int(rpm_raw) if rpm_raw else 0,
        "rpd": int(rpd_raw) if rpd_raw else 0,
        "tpd": int(tpd_raw) if tpd_raw else 0,
        "rpm_ttl": max(0, rpm_ttl),
        "rpd_ttl": max(0, rpd_ttl),
        "tpd_ttl": max(0, tpd_ttl),
    }


# ── Phase 11A: public API (/api/v1) rate limiting ────────────────────────────
#
# Two differences from the Telegram helpers above:
#   1. The "subject" can be either a Telegram ID (JWT-authed request) or
#      an API-key UUID, so the key schema carries a type tag.
#   2. A sliding 10-second burst guard sits on top of the fixed-window
#      rpm/rpd/tpd checks to catch thundering-herd patterns that slip
#      past a minute-grained counter.


def subject_id_from_auth(auth_ctx: Any) -> tuple[str, str]:
    """Extract (subject_type, subject_id) from an AuthContext.

    Returns ``("key", <api_key_id>)`` for API-key auth and
    ``("tid", <telegram_id>)`` for JWT auth. Defined here so the helpers
    below never take a concrete ``AuthContext`` import — the rate_limit
    package stays free of ``kycai.api`` dependencies.
    """
    if getattr(auth_ctx, "auth_method", None) == "api_key" and auth_ctx.api_key_id is not None:
        return ("key", str(auth_ctx.api_key_id))
    return ("tid", str(auth_ctx.user_tid))


async def check_vault_api_request_limit(
    redis: Any,
    subject_id: str,
    subject_type: str,
    plan: str,
    *,
    burst_guard: bool = True,
    now: int | None = None,
) -> None:
    """Fixed-window rpm/rpd + sliding burst check for /api/v1 traffic.

    Raises :class:`RateLimitError` with ``limit_type``, ``limit_value``
    and ``retry_after`` set so the HTTP adapter (Commit 5) can issue a
    correct ``429 + Retry-After`` response.

    ``None`` values in the plan config mean "unlimited" — short-circuit.
    Passing ``burst_guard=False`` skips the ZSET layer for callers that
    run against backends without sorted-set support.
    """
    limits = get_vault_api_limits(plan)
    rpm_limit = limits["rpm"]
    rpd_limit = limits["rpd"]

    if rpm_limit is None and rpd_limit is None:
        return

    if now is None:
        now = int(time.time())

    # Fixed-window rpm
    if rpm_limit is not None:
        minute_bucket = now // 60
        rpm_key = f"vault_api:rpm:{subject_type}:{subject_id}:{minute_bucket}"
        current = await redis.incr(rpm_key)
        if current == 1:
            await redis.expire(rpm_key, _VAULT_API_RPM_TTL)
        if current > rpm_limit:
            retry_after = 60 - (now % 60) or 1
            raise RateLimitError(
                f"vault_api rpm exceeded: {current}/{rpm_limit}",
                limit_type="rpm",
                limit_value=rpm_limit,
                retry_after=retry_after,
            )

    # Fixed-window rpd
    if rpd_limit is not None:
        day_bucket = now // 86_400
        rpd_key = f"vault_api:rpd:{subject_type}:{subject_id}:{day_bucket}"
        current_day = await redis.incr(rpd_key)
        if current_day == 1:
            await redis.expire(rpd_key, _VAULT_API_RPD_TTL)
        if current_day > rpd_limit:
            retry_after = 86_400 - (now % 86_400) or 1
            raise RateLimitError(
                f"vault_api rpd exceeded: {current_day}/{rpd_limit}",
                limit_type="rpd",
                limit_value=rpd_limit,
                retry_after=retry_after,
            )

    # Sliding 10-second burst guard
    burst_limit = limits["rpm_burst"]
    if burst_guard and burst_limit is not None:
        burst_key = f"vault_api:burst:{subject_type}:{subject_id}"
        # Unique member per call — timestamp + the running count on this
        # second so two requests in the same second don't dedupe into one
        # ZSET member.
        member = f"{now}:{await redis.incr(f'{burst_key}:seq')}"
        await redis.expire(f"{burst_key}:seq", _VAULT_API_BURST_TTL)

        pipe = redis.pipeline()
        pipe.zadd(burst_key, {member: float(now)})
        pipe.zremrangebyscore(burst_key, 0, now - _VAULT_API_BURST_WINDOW_S)
        pipe.zcard(burst_key)
        pipe.expire(burst_key, _VAULT_API_BURST_TTL)
        results = await pipe.execute()
        count = int(results[2])

        if count > burst_limit:
            raise RateLimitError(
                f"vault_api burst exceeded: {count}/{burst_limit} per {_VAULT_API_BURST_WINDOW_S}s",
                limit_type="burst",
                limit_value=burst_limit,
                retry_after=_VAULT_API_BURST_WINDOW_S,
            )


async def consume_vault_api_tokens(
    redis: Any,
    subject_id: str,
    subject_type: str,
    plan: str,
    tokens: int,
    *,
    now: int | None = None,
) -> None:
    """Consume *tokens* from the ``vault_api.tpd`` budget for the subject.

    Called by RAG-powered endpoints (e.g. ``/v1/search`` with embeddings).
    Raises :class:`RateLimitError` if the daily budget is exceeded.
    """
    if tokens <= 0:
        return
    limits = get_vault_api_limits(plan)
    tpd_limit = limits["tpd"]
    if tpd_limit is None:
        return

    if now is None:
        now = int(time.time())
    day_bucket = now // 86_400
    tpd_key = f"vault_api:tpd:{subject_type}:{subject_id}:{day_bucket}"

    current = await redis.incrby(tpd_key, tokens)
    if current == tokens:
        await redis.expire(tpd_key, _VAULT_API_TPD_TTL)
    if current > tpd_limit:
        retry_after = 86_400 - (now % 86_400) or 1
        raise RateLimitError(
            f"vault_api tpd exceeded: {current}/{tpd_limit}",
            limit_type="tpd",
            limit_value=tpd_limit,
            retry_after=retry_after,
        )


async def get_vault_api_usage(
    redis: Any,
    subject_id: str,
    subject_type: str,
    *,
    now: int | None = None,
) -> dict[str, int]:
    """Return current vault_api counters for the subject.

    Intended for the Phase 11B ``/v1/me/usage`` response. Returns the
    rpm bucket value (current minute), rpd bucket value (current day)
    and tpd consumed (current day). Missing keys report 0.
    """
    if now is None:
        now = int(time.time())
    minute_bucket = now // 60
    day_bucket = now // 86_400

    rpm_raw = await redis.get(f"vault_api:rpm:{subject_type}:{subject_id}:{minute_bucket}")
    rpd_raw = await redis.get(f"vault_api:rpd:{subject_type}:{subject_id}:{day_bucket}")
    tpd_raw = await redis.get(f"vault_api:tpd:{subject_type}:{subject_id}:{day_bucket}")

    return {
        "rpm": int(rpm_raw) if rpm_raw else 0,
        "rpd": int(rpd_raw) if rpd_raw else 0,
        "tpd": int(tpd_raw) if tpd_raw else 0,
    }
