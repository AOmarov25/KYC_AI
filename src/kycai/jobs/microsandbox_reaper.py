"""Microsandbox idle-reaper.

Same pattern as :mod:`kycai.jobs.sandbox_reaper` but for the
Phase 13 user-facing micro container family. Containers labelled
``kyc.role=microsandbox`` whose ``StartedAt`` is older than
``IDLE_TIMEOUT_SEC`` and which haven't been touched recently get
killed + removed; the named volume is preserved so the next call
spins up a fresh container against the same workspace.

Tick interval: 60 s — the spec's idle TTL is 5 min, so a 1-minute
sweep is fine-grained enough.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog
from apscheduler.triggers.interval import IntervalTrigger

from kycai.jobs.scheduler import get_scheduler
from kycai.microsandbox import profile as P

log = structlog.get_logger(__name__)


async def run_once(*, idle_timeout_sec: int = P.IDLE_TIMEOUT_SEC) -> int:
    """One sweep. Returns the count of containers reaped.

    Blocking docker calls run in the default executor.
    """
    loop = asyncio.get_running_loop()

    def _do() -> int:
        try:
            import docker
            from docker.errors import APIError, NotFound
        except Exception as exc:  # pragma: no cover
            log.debug("microsandbox.reaper.docker_missing", error=str(exc))
            return 0
        try:
            client = docker.from_env()
        except Exception as exc:  # pragma: no cover
            log.warning("microsandbox.reaper.docker_init_failed", error=str(exc))
            return 0
        cutoff = datetime.now(UTC) - timedelta(seconds=idle_timeout_sec)
        reaped = 0
        try:
            containers = client.containers.list(
                all=True,
                filters={"label": f"{P.LABEL_ROLE}={P.LABEL_ROLE_VALUE}"},
            )
        except APIError as exc:
            log.warning("microsandbox.reaper.list_failed", error=str(exc))
            return 0

        for c in containers:
            started_iso = c.attrs.get("State", {}).get("StartedAt")
            if not started_iso:
                continue
            try:
                started = datetime.fromisoformat(
                    started_iso.replace("Z", "+00:00")
                )
            except ValueError:
                continue
            if started > cutoff:
                continue
            # The container is older than the idle TTL by start time —
            # but it might still be busy executing a long-running task
            # (exec timeout is up to 30 min). Don't kill while the
            # user's command is mid-flight: ``top()`` lists every
            # process currently in the container's PID namespace; if
            # anything beyond the original ``sleep infinity`` is
            # running, treat as busy and skip.
            try:
                top = c.top()
                procs = top.get("Processes") or []
                busy = False
                for row in procs:
                    if not row:
                        continue
                    joined = " ".join(str(s) for s in row).lower()
                    if "sleep infinity" in joined:
                        continue
                    busy = True
                    break
                if busy:
                    log.debug(
                        "microsandbox.reaper.busy_skip", name=c.name,
                    )
                    continue
            except APIError as exc:
                log.debug(
                    "microsandbox.reaper.top_failed",
                    name=c.name, error=str(exc),
                )
                # Err on the side of NOT killing — better a leaked
                # container the next sweep cleans than a killed
                # in-flight task.
                continue
            try:
                c.stop(timeout=2)
            except APIError:
                pass
            try:
                c.remove(force=True)
                reaped += 1
                log.info(
                    "microsandbox.reaper.killed",
                    name=c.name,
                    started_at=started_iso,
                )
            except (NotFound, APIError) as exc:
                log.warning(
                    "microsandbox.reaper.remove_failed",
                    name=c.name,
                    error=str(exc),
                )
        return reaped

    return await loop.run_in_executor(None, _do)


async def tick() -> None:
    """Module-level entrypoint for APScheduler."""
    await run_once()


def register_job(
    *, interval_sec: int = 60, idle_timeout_sec: int = P.IDLE_TIMEOUT_SEC,
) -> None:
    scheduler = get_scheduler()
    scheduler.add_job(
        "kycai.jobs.microsandbox_reaper:tick",
        trigger=IntervalTrigger(seconds=interval_sec),
        id="microsandbox_reaper",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    log.info(
        "microsandbox.reaper.registered",
        interval_sec=interval_sec,
        idle_timeout_sec=idle_timeout_sec,
    )


__all__ = ["register_job", "run_once", "tick"]
