"""Per-user sandbox quota counters.

Stored in Redis under ``sandbox:ops:{tid}:{date}``. One exec = one op;
sandbox_write_file / read_file do NOT count (they're part of the iter
loop and counting them would make the quota unpredictable from the
user's perspective).

Semantics:

* ``has_sandbox(plan)`` is checked up-front by the /code handler — zero
  plan, zero ops allowed, short-circuit at request admission.
* Within a session, every ``sandbox_exec`` / ``sandbox_install`` call
  calls :func:`bump` which atomically increments and returns the new
  count. If the increment pushes us past the cap, the tool returns
  ``{"error": "quota_exceeded"}`` and the caller declines to run.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import structlog

from kycai.config.plans import get_sandbox_limit
from kycai.sandbox.config import REDIS_OPS_PREFIX

log = structlog.get_logger(__name__)


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _key(tid: int) -> str:
    return f"{REDIS_OPS_PREFIX}{tid}:{_today()}"


async def peek(redis: Any, tid: int) -> int:
    """Return today's exec count without mutating state."""
    try:
        raw = await redis.get(_key(tid))
    except Exception as exc:  # noqa: BLE001
        log.warning("sandbox.quota.peek_failed", tid=tid, error=str(exc))
        return 0
    if raw is None:
        return 0
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 0


async def allow_and_bump(redis: Any, tid: int, plan: str) -> tuple[bool, int, int]:
    """Atomically check + increment today's exec count.

    Returns ``(allowed, new_count, cap)`` where ``cap`` is ``-1`` when
    the tier is uncapped. Failure to talk to Redis fails open.
    """
    cap = get_sandbox_limit(plan)
    if cap == 0:
        return False, 0, 0
    if cap == -1:
        # Still bump so dashboards can show actual usage.
        try:
            new = await redis.incr(_key(tid))
            if new == 1:
                await redis.expire(_key(tid), 48 * 3600)
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "sandbox.quota.incr_failed_uncapped", tid=tid, error=str(exc)
            )
            new = 0
        return True, int(new or 0), -1

    try:
        new = await redis.incr(_key(tid))
        if new == 1:
            await redis.expire(_key(tid), 48 * 3600)
    except Exception as exc:  # noqa: BLE001
        log.warning("sandbox.quota.incr_failed", tid=tid, error=str(exc))
        # Fail open — don't block users because of infra hiccups.
        return True, 0, cap

    if new > cap:
        # Roll back so subsequent reads are honest.
        try:
            await redis.decr(_key(tid))
        except Exception:
            pass
        return False, int(new - 1), cap
    return True, int(new), cap
