"""Sandbox container reaper.

Runs on a 30-second tick; for each container labelled ``kyc.role=sandbox``
whose registry entry shows ``now - last_used_ts >= idle_ttl``, the
container is killed + removed and the registry row deleted. Orphan
containers without a registry row are reaped on the same schedule using
the docker-reported ``StartedAt`` as the age proxy.

Wired from :func:`kycai.jobs.scheduler.register_all_jobs`.
"""

from __future__ import annotations

from typing import Any

import structlog
from apscheduler.triggers.interval import IntervalTrigger

from kycai.jobs.scheduler import get_scheduler
from kycai.sandbox.config import DEFAULT_IDLE_TTL_SEC
from kycai.sandbox.session import list_idle_sessions, reap_session

log = structlog.get_logger(__name__)


async def run_once(redis: Any, *, idle_ttl_sec: int = DEFAULT_IDLE_TTL_SEC) -> int:
    """Sweep once. Returns number of sessions reaped."""
    reaped = 0
    idle = await list_idle_sessions(redis, idle_ttl_sec=idle_ttl_sec)
    for tid, name in idle:
        try:
            await reap_session(redis, tid, name)
            reaped += 1
            log.info("sandbox.reaper.killed", tid=tid, container=name)
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "sandbox.reaper.failed", tid=tid, container=name, error=str(exc)
            )
    return reaped


async def tick() -> None:
    """Module-level tick so APScheduler's SQLAlchemy jobstore can
    serialize the reference. The redis client is pulled from the global
    set by :func:`kycai.telegram.bot._build_runtime`.
    """
    from kycai.telegram.bot import _shared_redis_factory

    redis = _shared_redis_factory()
    if redis is None:
        return
    await run_once(redis, idle_ttl_sec=DEFAULT_IDLE_TTL_SEC)


def register_job(
    redis_factory: Any = None,  # kept for API compat; ignored
    *,
    interval_sec: int = 30,
    idle_ttl_sec: int = DEFAULT_IDLE_TTL_SEC,
) -> None:
    """Register the reaper tick on the process-global scheduler."""
    scheduler = get_scheduler()
    scheduler.add_job(
        "kycai.jobs.sandbox_reaper:tick",
        trigger=IntervalTrigger(seconds=interval_sec),
        id="sandbox_reaper",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    log.info(
        "sandbox.reaper.registered",
        interval_sec=interval_sec,
        idle_ttl_sec=idle_ttl_sec,
    )
