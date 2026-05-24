"""Orphan file detection job (Phase 9A commit 3).

Scans every user's vault directory and reports files on disk that have no
matching ``user_notes`` row. Orphans indicate filesystem drift — either a
create that failed after the file was written but before the DB commit,
or an out-of-band edit. The job only reports; humans review and decide
whether to reconcile. Auto-delete is explicitly out of scope so a
transient DB outage cannot vaporise user content.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable

import structlog
from apscheduler.triggers.cron import CronTrigger
from prometheus_client import Counter, Gauge
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from kycai.config import get_settings
from kycai.db.models import User, UserNote
from kycai.db.session import build_engine, build_session_factory
from kycai.jobs.scheduler import get_scheduler

logger = structlog.get_logger(__name__)

JOB_ID = "orphan_detection"


vault_orphan_detection_runs_total = Counter(
    "kycai_vault_orphan_detection_runs_total",
    "Orphan-file detection job executions, labelled by outcome status.",
    ["status"],
)

vault_orphan_files_found = Gauge(
    "kycai_vault_orphan_files_found",
    "Files on disk with no matching user_notes row (last completed run).",
)

vault_orphan_files_found_by_user = Gauge(
    "kycai_vault_orphan_files_found_by_user",
    "Orphan-file count per telegram_id (last completed run).",
    ["telegram_id"],
)


def _iter_user_vault_dirs(workspace_root: Path) -> list[tuple[int, Path]]:
    """Return list of (telegram_id, vault_path) for every populated vault."""
    result: list[tuple[int, Path]] = []
    if not workspace_root.exists():
        return result
    for child in workspace_root.iterdir():
        if not child.is_dir():
            continue
        try:
            telegram_id = int(child.name)
        except ValueError:
            continue
        vault = child / "vault"
        if vault.is_dir():
            result.append((telegram_id, vault))
    return result


async def _known_slugs_for_telegram_id(
    session: AsyncSession, telegram_id: int
) -> set[str]:
    """Return the set of live (non-deleted) slugs owned by *telegram_id*."""
    stmt = (
        select(UserNote.slug)
        .join(User, User.id == UserNote.user_id)
        .where(User.telegram_id == telegram_id)
    )
    rows = (await session.execute(stmt)).all()
    return {row[0] for row in rows}


async def run_orphan_detection(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    workspace_root: str | Path | None = None,
) -> dict[str, int | dict[int, int]]:
    """Execute one orphan-detection pass.

    Returns a summary dict with:
    - ``scanned_users``: how many vault dirs we inspected
    - ``scanned_files``: total .md files found across all vaults
    - ``orphans``: total files without a matching DB row
    - ``by_user``: {telegram_id: orphan_count}
    """
    if workspace_root is None:
        workspace_root = Path(get_settings().workspace_root)
    else:
        workspace_root = Path(workspace_root)

    by_user: dict[int, int] = {}
    summary: dict[str, int | dict[int, int]] = {
        "scanned_users": 0,
        "scanned_files": 0,
        "orphans": 0,
        "by_user": by_user,
    }

    try:
        async with session_factory() as session:
            for telegram_id, vault in _iter_user_vault_dirs(workspace_root):
                summary["scanned_users"] = int(summary["scanned_users"]) + 1
                known = await _known_slugs_for_telegram_id(session, telegram_id)
                user_orphans = 0
                for md_file in vault.glob("*.md"):
                    summary["scanned_files"] = int(summary["scanned_files"]) + 1
                    slug = md_file.stem
                    if slug not in known:
                        user_orphans += 1
                        logger.info(
                            "orphan_file_detected",
                            telegram_id=telegram_id,
                            slug=slug,
                            path=str(md_file),
                        )
                vault_orphan_files_found_by_user.labels(
                    telegram_id=str(telegram_id)
                ).set(user_orphans)
                if user_orphans:
                    by_user[telegram_id] = user_orphans
                summary["orphans"] = int(summary["orphans"]) + user_orphans
    except Exception as exc:
        vault_orphan_detection_runs_total.labels(status="error").inc()
        logger.warning("orphan_detection_run_failed", error=str(exc))
        raise

    vault_orphan_detection_runs_total.labels(status="ok").inc()
    vault_orphan_files_found.set(int(summary["orphans"]))
    logger.info(
        "orphan_detection_completed",
        scanned_users=summary["scanned_users"],
        scanned_files=summary["scanned_files"],
        orphans=summary["orphans"],
    )
    return summary


async def _orphan_detection_scheduled() -> None:
    """Entry point registered with APScheduler (weekly Sunday 04:00 UTC)."""
    engine = build_engine()
    factory = build_session_factory(engine)
    try:
        await run_orphan_detection(factory)
    finally:
        await engine.dispose()


def register() -> None:
    scheduler = get_scheduler()
    scheduler.add_job(
        _orphan_detection_scheduled,
        trigger=CronTrigger(day_of_week="sun", hour=4, minute=0),
        id=JOB_ID,
        replace_existing=True,
    )
    logger.info("orphan_detection_registered", schedule="weekly Sun 04:00 UTC")
