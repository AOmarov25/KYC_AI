"""Retention cleanup job (Phase 9A commit 2).

Hard-deletes notes that have been soft-deleted (``user_notes.deleted_at``
set) longer than their tier's retention SLA. The addendum §6 two-phase
deletion flow relies on a background sweeper so the soft-delete remains
reversible inside the window and is then permanently reclaimed.

Scheduling lives in :mod:`kycai.jobs.scheduler.register_all_jobs` — this
module only owns the semantics of one run.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

import structlog
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from kycai.config import get_settings
from kycai.config.plans import get_vault_retention_days
from kycai.db.models import User, UserNote
from kycai.db.session import build_engine, build_session_factory
from kycai.jobs.scheduler import get_scheduler
from kycai.vault.metrics import (
    vault_retention_cleanup_files_missing_total,
    vault_retention_cleanup_last_success_timestamp,
    vault_retention_cleanup_notes_purged_total,
    vault_retention_cleanup_runs_total,
)
from kycai.vault.paths import VaultPathError, safe_note_path, vault_path_for_user

logger = structlog.get_logger(__name__)

JOB_ID = "retention_cleanup"

# The min retention used to short-list candidates in SQL; per-user cutoff is
# checked in Python against the individual plan's retention_days. Any plan
# with a smaller value than this must be reflected here too.
_MIN_RETENTION_DAYS = 30


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(dt: datetime) -> datetime:
    """Treat naive datetimes as UTC so comparisons are always well-defined."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


async def _load_candidates(session: AsyncSession, cutoff: datetime) -> list[tuple[UserNote, User]]:
    stmt = (
        select(UserNote, User)
        .join(User, User.id == UserNote.user_id)
        .where(UserNote.deleted_at.isnot(None))
        .where(UserNote.deleted_at < cutoff)
    )
    rows = (await session.execute(stmt)).all()
    return [(row[0], row[1]) for row in rows]


def _eligible(note: UserNote, user: User, now: datetime) -> bool:
    """Return True if *note* is past the per-plan retention horizon."""
    if note.deleted_at is None:
        return False
    plan = getattr(user, "plan", None) or "free"
    plan_name = plan.value if hasattr(plan, "value") else str(plan)
    retention_days = get_vault_retention_days(plan_name)
    cutoff = now - timedelta(days=retention_days)
    return _as_utc(note.deleted_at) < cutoff


def _delete_note_file(workspace_root: Path, user: User, note: UserNote) -> bool:
    """Delete the backing .md file. Returns True if the file existed."""
    telegram_id = getattr(user, "telegram_id", None)
    if telegram_id is None:
        # No telegram identity means no file path — DB row is the only state.
        return False
    try:
        vault = vault_path_for_user(workspace_root, int(telegram_id))
        path = safe_note_path(vault, note.slug)
    except VaultPathError:
        return False
    if not path.exists():
        return False
    path.unlink()
    return True


async def run_retention_cleanup(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    workspace_root: str | Path | None = None,
    now: Callable[[], datetime] = _utcnow,
) -> dict[str, int]:
    """Execute one retention-cleanup pass.

    Returns a summary dict with counts. Errors during a single note's
    cleanup are logged and swallowed — a single bad file must not prevent
    purging the rest.
    """
    started = now()
    if workspace_root is None:
        workspace_root = Path(get_settings().workspace_root)
    else:
        workspace_root = Path(workspace_root)

    summary = {"candidates": 0, "purged": 0, "missing_files": 0, "errors": 0}
    cutoff = started - timedelta(days=_MIN_RETENTION_DAYS)

    try:
        async with session_factory() as session:
            pairs = await _load_candidates(session, cutoff)
            summary["candidates"] = len(pairs)

            for note, user in pairs:
                if not _eligible(note, user, started):
                    continue
                plan = getattr(user, "plan", None) or "free"
                plan_name = plan.value if hasattr(plan, "value") else str(plan)
                try:
                    file_existed = _delete_note_file(workspace_root, user, note)
                    if not file_existed:
                        summary["missing_files"] += 1
                        vault_retention_cleanup_files_missing_total.inc()
                    # NoteChunk rows cascade via FK ON DELETE CASCADE.
                    await session.delete(note)
                    summary["purged"] += 1
                    vault_retention_cleanup_notes_purged_total.labels(
                        tier=plan_name
                    ).inc()
                except Exception as exc:  # pragma: no cover - defensive
                    summary["errors"] += 1
                    logger.warning(
                        "retention_cleanup_note_failed",
                        note_id=str(note.id),
                        error=str(exc),
                    )
            await session.commit()
    except Exception as exc:
        vault_retention_cleanup_runs_total.labels(status="error").inc()
        logger.warning("retention_cleanup_run_failed", error=str(exc))
        raise

    vault_retention_cleanup_runs_total.labels(status="ok").inc()
    # Freshness gauge — the alert rule uses this rather than
    # increase([48h]) because a daily-cadence counter produces a first-run
    # false positive under extrapolation. See
    # logs/phase-9B-r2-retention-diagnosis.md for the full write-up.
    vault_retention_cleanup_last_success_timestamp.set(time.time())
    logger.info(
        "retention_cleanup_completed",
        candidates=summary["candidates"],
        purged=summary["purged"],
        missing_files=summary["missing_files"],
        errors=summary["errors"],
    )
    return summary


async def _retention_cleanup_scheduled() -> None:
    """Entry point registered with APScheduler.

    The scheduler does not carry app state, so this helper builds its own
    short-lived engine + session factory per run.
    """
    engine = build_engine()
    factory = build_session_factory(engine)
    try:
        await run_retention_cleanup(factory)
    finally:
        await engine.dispose()


def register() -> None:
    """Register the retention cleanup job on the global scheduler."""
    scheduler = get_scheduler()
    scheduler.add_job(
        _retention_cleanup_scheduled,
        trigger=CronTrigger(hour=3, minute=0),  # daily 03:00 UTC
        id=JOB_ID,
        replace_existing=True,
    )
    logger.info("retention_cleanup_registered", schedule="daily 03:00 UTC")
