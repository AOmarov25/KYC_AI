"""Per-domain sliding-window rate-limit for outbound web fetches.

Operator concern (2026-04-27): a runaway LLM tool-call loop (we
empirically saw 15-iteration loops on broken pipelines) could fire
``web_fetch('https://example.com')`` 100 times within seconds.
Without a per-host rate-limit:

  • Site operators see hammering — quick path to a temporary IP ban
  • Phase 26 vault_ingest_url + auto_loop bugs amplify the problem
  • Crawl-Delay directives in robots.txt are ignored
  • Tool-quota counters get burnt for nothing

This module implements a Redis-backed sliding-window counter per
domain. Each ``web_fetch`` call enters via :func:`acquire`; the
function increments the second + minute windows atomically and
raises :class:`RateLimited` if either limit is breached.

Limits chosen conservatively (2026-04-27):
  • 5 requests / second per domain
  • 60 requests / minute per domain

These exceed normal user behaviour by ~10× — only loops or genuinely
heavy ingestion hit them. The loops are exactly what we want to
catch.

Implementation
--------------
INCR + EXPIRE on two keys:

  rate:web_fetch:<host>:s     — bucket for current second
  rate:web_fetch:<host>:m     — bucket for current minute

The bucket key has the timestamp embedded (``s = unix_time``,
``m = unix_time // 60``) so old buckets expire naturally. EXPIRE is
set to ``window + 1s`` so even on Redis lag the key disappears
without the next window seeing stale counts.

The pattern is exactly what GitHub / Stripe / Cloudflare use for
per-key API limiting and is well-tested under contention.

Fail-open
---------
Any Redis error (unreachable, timeout, BUSY) → ``acquire`` returns
without raising. We never want a rate-limiter glitch to block a
legitimate fetch. Operators see ``rate_limit.redis_error`` log
lines and can decide to harden later.
"""

from __future__ import annotations

import time
from typing import Any, Final
from urllib.parse import urlparse

import structlog

log = structlog.get_logger(__name__)


_BUCKET_PREFIX: Final[str] = "rate:web_fetch"

# Per-domain limits. Tuned for our scale (single bot, ~3 admins,
# rare power-user). If we ever ship to a public SaaS surface, these
# need to scale per-tenant — but that's a future Phase.
_PER_SEC_LIMIT: Final[int] = 5
_PER_MIN_LIMIT: Final[int] = 60


class RateLimited(Exception):
    """Raised by :func:`acquire` when the per-domain rate-limit fires.

    The caller should surface this to the LLM as a structured tool
    error so the model knows to back off (and not retry in a tight
    loop).
    """

    def __init__(self, host: str, window: str, limit: int):
        self.host = host
        self.window = window
        self.limit = limit
        super().__init__(
            f"rate_limited: {host} hit {limit}/{window} cap; back off and retry"
        )


def _host_of(url: str) -> str:
    """Extract a normalised host from *url*. Returns ``""`` on failure."""
    try:
        return (urlparse(url).hostname or "").lower()
    except Exception:  # noqa: BLE001
        return ""


async def acquire(redis: Any, url: str) -> None:
    """Increment per-domain counters and raise :class:`RateLimited` on cap.

    Pass ``redis=None`` to skip the check (e.g. tests, fail-open
    paths, rare callers that already have their own throttling).
    """
    if redis is None:
        return
    host = _host_of(url)
    if not host:
        return  # malformed URL — let the caller's own validation handle it

    now = int(time.time())
    sec_bucket = f"{_BUCKET_PREFIX}:{host}:s:{now}"
    min_bucket = f"{_BUCKET_PREFIX}:{host}:m:{now // 60}"

    try:
        # Pipeline keeps the two INCR + EXPIRE pairs atomic on the
        # client side and minimises round-trips (4 ops → 1 RTT).
        pipe = redis.pipeline()
        pipe.incr(sec_bucket)
        pipe.expire(sec_bucket, 2)         # +1s grace for Redis lag
        pipe.incr(min_bucket)
        pipe.expire(min_bucket, 65)        # +5s grace
        results = await pipe.execute()
    except Exception as exc:  # noqa: BLE001 — fail open
        log.warning(
            "rate_limit.redis_error", host=host, url=url[:120], error=str(exc)
        )
        return

    # results = [sec_count, expire_ok, min_count, expire_ok]
    try:
        sec_count = int(results[0])
        min_count = int(results[2])
    except (IndexError, TypeError, ValueError):
        return

    if sec_count > _PER_SEC_LIMIT:
        log.info(
            "rate_limit.tripped",
            host=host,
            window="1s",
            count=sec_count,
            limit=_PER_SEC_LIMIT,
        )
        raise RateLimited(host, "1s", _PER_SEC_LIMIT)
    if min_count > _PER_MIN_LIMIT:
        log.info(
            "rate_limit.tripped",
            host=host,
            window="1m",
            count=min_count,
            limit=_PER_MIN_LIMIT,
        )
        raise RateLimited(host, "1m", _PER_MIN_LIMIT)


__all__ = ["RateLimited", "acquire"]
