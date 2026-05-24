"""APScheduler wiring with Postgres-backed jobstore (Phase 9A).

The scheduler persists jobs in the ``apscheduler_jobs`` table so pending
runs survive bot restarts. Tests use the in-memory jobstore by passing
``database_url=None`` to :func:`build_scheduler`.
"""

from __future__ import annotations

from typing import Optional

import structlog
from apscheduler.executors.asyncio import AsyncIOExecutor
from apscheduler.jobstores.memory import MemoryJobStore
from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
from apscheduler.schedulers.asyncio import AsyncIOScheduler

logger = structlog.get_logger(__name__)

_scheduler: Optional[AsyncIOScheduler] = None

_JOB_DEFAULTS = {
    "coalesce": True,
    "max_instances": 1,
    "misfire_grace_time": 3600,
}


def _to_sync_url(async_url: str) -> str:
    """Convert an asyncpg URL to the sync psycopg (v3) form APScheduler needs.

    SQLAlchemy would default the bare ``postgresql://`` scheme to psycopg2
    which is not installed, so we pin the v3 driver explicitly.
    """
    if async_url.startswith("postgresql+asyncpg://"):
        return "postgresql+psycopg://" + async_url[len("postgresql+asyncpg://") :]
    if async_url.startswith("postgresql+psycopg_async://"):
        return "postgresql+psycopg://" + async_url[len("postgresql+psycopg_async://") :]
    if async_url.startswith("postgresql://"):
        return "postgresql+psycopg://" + async_url[len("postgresql://") :]
    return async_url


def build_scheduler(database_url: str | None) -> AsyncIOScheduler:
    """Create a fresh scheduler. ``None`` database URL selects the memory jobstore.

    The memory store is used exclusively by unit tests; production always
    supplies a Postgres URL so job state survives restarts.
    """
    if database_url:
        jobstore = SQLAlchemyJobStore(
            url=_to_sync_url(database_url), tablename="apscheduler_jobs"
        )
    else:
        jobstore = MemoryJobStore()

    return AsyncIOScheduler(
        jobstores={"default": jobstore},
        executors={"default": AsyncIOExecutor()},
        job_defaults=_JOB_DEFAULTS,
        timezone="UTC",
    )


def get_scheduler() -> AsyncIOScheduler:
    """Return the process-global scheduler, constructing it on first call."""
    global _scheduler
    if _scheduler is None:
        from kycai.config import get_settings

        _scheduler = build_scheduler(get_settings().database_url)
    return _scheduler


def set_scheduler(scheduler: AsyncIOScheduler | None) -> None:
    """Inject (or clear) the global scheduler. Used by tests and app lifecycle."""
    global _scheduler
    _scheduler = scheduler


def reset_scheduler() -> None:
    """Clear the global scheduler without shutting it down (tests)."""
    global _scheduler
    _scheduler = None


async def start_scheduler() -> AsyncIOScheduler:
    """Start the global scheduler if it is not already running."""
    scheduler = get_scheduler()
    if not scheduler.running:
        scheduler.start()
        logger.info("scheduler_started", jobs=len(scheduler.get_jobs()))
    return scheduler


async def shutdown_scheduler() -> None:
    """Stop the global scheduler and clear the singleton."""
    global _scheduler
    if _scheduler is not None and _scheduler.running:
        _scheduler.shutdown(wait=True)
        logger.info("scheduler_stopped")
    _scheduler = None


def register_all_jobs() -> int:
    """Register every recurring job defined in ``kycai.jobs``.

    Returns the number of jobs registered. Each sub-module fails closed —
    a broken import or configuration problem in one job must not prevent
    other jobs from being registered.
    """
    count = 0

    try:
        from kycai.jobs import retention_cleanup

        retention_cleanup.register()
        count += 1
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("retention_cleanup_register_failed", error=str(exc))

    try:
        from kycai.jobs import orphan_detection

        orphan_detection.register()
        count += 1
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("orphan_detection_register_failed", error=str(exc))

    try:
        from kycai.jobs import rag_reindex_repair

        rag_reindex_repair.register()
        count += 1
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("rag_reindex_repair_register_failed", error=str(exc))

    try:
        from kycai.jobs import backup

        backup.register()
        count += 3  # postgres hourly + vault daily + monthly verify
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("backup_register_failed", error=str(exc))

    try:
        from kycai.jobs import dr_drill

        dr_drill.register()
        count += 1  # monthly full-restore drill
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("dr_drill_register_failed", error=str(exc))

    try:
        from kycai.jobs import trial_revert

        trial_revert.register()
        count += 1  # 1-min interval — closed-test trial auto-revert
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("trial_revert_register_failed", error=str(exc))

    try:
        from kycai.jobs import sandbox_reaper
        from kycai.telegram.bot import _shared_redis_factory

        sandbox_reaper.register_job(_shared_redis_factory)
        count += 1  # 30s interval — idle sandbox container reap
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("sandbox_reaper_register_failed", error=str(exc))

    try:
        from kycai.jobs import microsandbox_reaper

        microsandbox_reaper.register_job()
        count += 1  # 60s interval — Phase 13 micro-sandbox idle reap
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("microsandbox_reaper_register_failed", error=str(exc))

    try:
        from kycai.jobs import onion_audit_summary

        onion_audit_summary.register()
        count += 1  # daily 06:30 UTC — /onionKyc audit summary to admins
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("onion_audit_summary_register_failed", error=str(exc))

    logger.info("jobs_registered", count=count)
    return count
