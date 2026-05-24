"""RAG reindex repair job (Phase 9A commit 4).

Finds notes whose current-revision chunks have a NULL ``embedding`` column
— typically because the embedding endpoint was transiently unreachable
when the note was first indexed — and re-runs the indexer so the chunks
become searchable.

Runs every 6 hours so transient outages are repaired within one working
afternoon without being so frequent that a persistent outage causes a
tight retry loop.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Awaitable, Callable

import structlog
from apscheduler.triggers.cron import CronTrigger
from prometheus_client import Counter
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from kycai.config import get_settings
from kycai.db.models import NoteChunk, User, UserNote
from kycai.db.session import build_engine, build_session_factory
from kycai.jobs.scheduler import get_scheduler
from kycai.vault.metrics import vault_index_backlog_size
from kycai.vault.paths import VaultPathError, safe_note_path, vault_path_for_user

logger = structlog.get_logger(__name__)

JOB_ID = "rag_reindex_repair"

# Notes younger than this are excluded so the repair job does not race a
# live create/update that hasn't finished its first indexing pass yet.
MIN_AGE_MINUTES = 10


vault_rag_repair_runs_total = Counter(
    "kycai_vault_rag_repair_runs_total",
    "RAG reindex repair executions, labelled by outcome status.",
    ["status"],
)

vault_rag_repair_notes_total = Counter(
    "kycai_vault_rag_repair_notes_total",
    "Notes re-indexed by the repair job, labelled by outcome.",
    ["outcome"],
)


ReindexCallable = Callable[[AsyncSession, UserNote, str], Awaitable[int]]


async def _default_reindex(
    session: AsyncSession, note: UserNote, body: str
) -> int:
    """Default reindex implementation — delegates to vault.indexer.index_note."""
    from kycai.vault.indexer import index_note

    return await index_note(session, note, body)


async def find_notes_needing_repair(
    session: AsyncSession, *, min_age: timedelta = timedelta(minutes=MIN_AGE_MINUTES)
) -> list[UserNote]:
    """Return notes with at least one live chunk at the current revision
    that has a NULL embedding and are older than *min_age*.

    Deleted notes (deleted_at IS NOT NULL) are excluded — they don't need
    reindex and retention cleanup will purge them.
    """
    cutoff = datetime.now(timezone.utc) - min_age

    stmt = (
        select(UserNote)
        .join(
            NoteChunk,
            (NoteChunk.note_id == UserNote.id)
            & (NoteChunk.revision == UserNote.revision)
            & (NoteChunk.is_tombstoned.is_(False))
            & (NoteChunk.embedding.is_(None)),
        )
        .where(UserNote.deleted_at.is_(None))
        .where(UserNote.updated_at < cutoff)
        .distinct()
    )
    rows = (await session.execute(stmt)).scalars().all()
    return list(rows)


async def repair_one_note(
    session: AsyncSession,
    note: UserNote,
    *,
    workspace_root: Path,
    reindex: ReindexCallable,
) -> str:
    """Repair a single note. Returns one of:

    - ``"repaired"`` — indexer ran and succeeded
    - ``"missing_file"`` — .md file is not on disk, cannot repair
    - ``"no_owner"`` — user row gone or has no telegram_id
    - ``"failed"``   — indexer raised; caller must move on
    """
    owner = await session.get(User, note.user_id)
    if owner is None or owner.telegram_id is None:
        return "no_owner"

    try:
        vault = vault_path_for_user(workspace_root, int(owner.telegram_id))
        path = safe_note_path(vault, note.slug)
    except VaultPathError:
        return "missing_file"

    if not path.exists():
        return "missing_file"

    body = path.read_text(encoding="utf-8")
    try:
        await reindex(session, note, body)
    except Exception as exc:
        logger.warning(
            "rag_reindex_repair_failed",
            note_id=str(note.id),
            error=str(exc),
        )
        return "failed"
    return "repaired"


async def run_rag_reindex_repair(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    workspace_root: str | Path | None = None,
    reindex: ReindexCallable | None = None,
) -> dict[str, int]:
    """Execute one repair pass. Returns a summary of outcomes."""
    if workspace_root is None:
        workspace_root = Path(get_settings().workspace_root)
    else:
        workspace_root = Path(workspace_root)

    if reindex is None:
        reindex = _default_reindex

    summary = {
        "candidates": 0,
        "repaired": 0,
        "missing_file": 0,
        "no_owner": 0,
        "failed": 0,
    }

    try:
        async with session_factory() as session:
            notes = await find_notes_needing_repair(session)
            summary["candidates"] = len(notes)
            # Publish the observed backlog before we start draining it so the
            # Phase 9C dashboard/alert sees the queue size per run, not a
            # post-repair zero reading.
            vault_index_backlog_size.set(len(notes))
            for note in notes:
                outcome = await repair_one_note(
                    session,
                    note,
                    workspace_root=workspace_root,
                    reindex=reindex,
                )
                summary[outcome] = summary.get(outcome, 0) + 1
                vault_rag_repair_notes_total.labels(outcome=outcome).inc()
    except Exception as exc:
        vault_rag_repair_runs_total.labels(status="error").inc()
        logger.warning("rag_reindex_repair_run_failed", error=str(exc))
        raise

    vault_rag_repair_runs_total.labels(status="ok").inc()
    logger.info("rag_reindex_repair_completed", **summary)
    return summary


async def _rag_reindex_repair_scheduled() -> None:
    engine = build_engine()
    factory = build_session_factory(engine)
    try:
        await run_rag_reindex_repair(factory)
    finally:
        await engine.dispose()


def register() -> None:
    scheduler = get_scheduler()
    scheduler.add_job(
        _rag_reindex_repair_scheduled,
        trigger=CronTrigger(hour="*/6", minute=17),  # every 6h at :17
        id=JOB_ID,
        replace_existing=True,
    )
    logger.info("rag_reindex_repair_registered", schedule="every 6h at :17 UTC")
