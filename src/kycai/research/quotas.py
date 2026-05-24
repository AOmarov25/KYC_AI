"""Monthly quota counter for ``/research``.

Lives in Redis, keyed per user per ``YYYY-MM``. TTL is set to roll off
at the end of the calendar month so the counter resets cleanly without
us having to schedule a cron job. Counter increments happen at session
*start* so a cancelled mid-flight run still costs the user one slot —
this matches the ergonomics every other quota in the codebase uses
(web_search, sandbox_exec_per_day, …) and prevents spamming free tries
by cancelling near-success runs.

Thin module — three functions:

* :func:`current_month` — UTC ``YYYY-MM`` for the quota key.
* :func:`peek_quota` — read-only check; raises
  :class:`ResearchQuotaExceeded` if the user has spent their cap.
* :func:`consume` — increment the counter, with TTL set to
  end-of-month on first write.
"""

from __future__ import annotations

import calendar
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog

from kycai.config.plans import get_research_quota
from kycai.research.models import quota_key

log = structlog.get_logger(__name__)


class ResearchQuotaExceeded(Exception):
    """User hit their per-month research cap."""

    def __init__(self, used: int, cap: int) -> None:
        super().__init__(f"used {used} of {cap}")
        self.used = used
        self.cap = cap


def current_month(now: datetime | None = None) -> str:
    now = now or datetime.now(UTC)
    return now.strftime("%Y-%m")


def _seconds_to_month_end(now: datetime | None = None) -> int:
    now = now or datetime.now(UTC)
    last_day = calendar.monthrange(now.year, now.month)[1]
    end = now.replace(
        day=last_day, hour=23, minute=59, second=59, microsecond=0
    ) + timedelta(seconds=1)
    return max(60, int((end - now).total_seconds()))


async def peek_quota(redis: Any, tid: int, plan: str) -> tuple[int, int]:
    """Return ``(used, cap)`` for *plan*. Raises
    :class:`ResearchQuotaExceeded` if exhausted.

    cap == 0 means feature disabled for this tier — handled the same
    way as exhaustion (used 0 of 0). cap == -1 means unlimited;
    *used* is still reported for telemetry but the gate always
    passes.
    """
    cap = get_research_quota(plan)
    if cap == 0:
        raise ResearchQuotaExceeded(0, 0)
    used = 0
    try:
        raw = await redis.get(quota_key(tid, current_month()))
        if raw is not None:
            if isinstance(raw, bytes):
                raw = raw.decode()
            used = int(raw)
    except Exception as exc:  # noqa: BLE001 - degraded path
        log.warning("research.quota.peek_failed", tid=tid, error=str(exc))
        return 0, cap
    if cap > 0 and used >= cap:
        raise ResearchQuotaExceeded(used, cap)
    return used, cap


async def consume(redis: Any, tid: int) -> int:
    """Increment the user's monthly counter. Returns the new used-
    count. TTL is refreshed to end-of-month every time so the value
    expires cleanly at the calendar boundary regardless of when the
    first increment of the month happened."""
    key = quota_key(tid, current_month())
    try:
        new_used = await redis.incr(key)
        await redis.expire(key, _seconds_to_month_end())
        return int(new_used)
    except Exception as exc:  # noqa: BLE001
        log.warning("research.quota.consume_failed", tid=tid, error=str(exc))
        return -1


__all__ = [
    "ResearchQuotaExceeded",
    "consume",
    "current_month",
    "peek_quota",
]
