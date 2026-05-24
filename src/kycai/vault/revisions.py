"""Revision snapshot + pruning (Phase 10C).

Every ``update_note`` / ``append_note`` in the repository captures a
pre-update snapshot of the ``user_notes`` row into ``note_revisions``
and, after the commit lands, trims the per-note history down to the
owning user's tier cap (``get_vault_revisions_limit``).

Split vs ``link_indexer``
-------------------------
``link_indexer.reindex_links`` runs AFTER the note commit because wikilink
state can be recomputed from the current body — a failure just leaves
the index stale until the next edit. Revisions are DESTRUCTIVE: once
the new body overwrites the file, the old body is gone from disk, so
the snapshot MUST be part of the same transaction as the update.

That's why this module exposes two functions:

* :func:`snapshot_revision` stages the insert on the caller's session
  and expects the caller to commit — keeping atomicity with the note
  update.
* :func:`prune_revisions` runs in its own transaction AFTER the commit
  and is best-effort: a failure here just leaves one extra row that
  the next edit will clean up.

Security
--------
Pruning is scoped to ``note_id`` alone (all revisions belong to one
note by construction). Retrieval / rollback paths in the repository
layer still filter on ``user_id`` — see the module docstring on
``NoteRevision``.
"""

from __future__ import annotations

import logging
import uuid

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from kycai.db.models import NoteRevision, UserNote


DEFAULT_HISTORY_LIMIT = 20

logger = logging.getLogger(__name__)


def snapshot_revision(
    session: AsyncSession,
    note: UserNote,
    body: str,
) -> NoteRevision:
    """Stage a pre-update snapshot of *note* on *session*.

    Caller is responsible for committing; this keeps the snapshot
    atomic with the update of ``user_notes.revision``. ``body`` is the
    CURRENT (pre-update) body read from disk before the atomic write
    overwrites it.

    ``revision_num`` is copied from ``note.revision`` as-is — i.e. the
    snapshot records the version *about to be replaced*, not the new
    version. Downstream UIs show this as "rev=N (before the edit)".
    """
    rev = NoteRevision(
        note_id=note.id,
        user_id=note.user_id,
        revision_num=note.revision,
        title=note.title,
        body=body,
        tags=list(note.tags or []),
        folder=note.folder,
        size_bytes=note.size_bytes,
    )
    session.add(rev)
    return rev


async def prune_revisions(
    session: AsyncSession,
    note_id: uuid.UUID,
    limit: int,
) -> int:
    """Trim ``note_revisions`` for *note_id* to keep the newest *limit* rows.

    * ``limit <= 0`` (unlimited / enterprise) is a no-op.
    * Oldest-first deletion: we order by ``revision_num`` ASC and drop
      the leading ``(total - limit)`` rows. ``revision_num`` is monotonic
      per note so "oldest" is unambiguous.
    * Runs in its own transaction — commits on exit. Failures are
      swallowed by the repository caller so a prune error can't void a
      successful update.

    Returns the number of rows actually deleted.
    """
    if limit <= 0:
        return 0

    count_stmt = select(func.count()).select_from(NoteRevision).where(
        NoteRevision.note_id == note_id
    )
    total = (await session.execute(count_stmt)).scalar_one()
    if total <= limit:
        return 0

    excess = total - limit
    # Pick the N oldest by revision_num ASC. Explicit id projection so the
    # DELETE uses a cheap IN-list rather than a correlated subquery.
    old_ids_stmt = (
        select(NoteRevision.id)
        .where(NoteRevision.note_id == note_id)
        .order_by(NoteRevision.revision_num.asc())
        .limit(excess)
    )
    old_ids = [row[0] for row in (await session.execute(old_ids_stmt)).all()]
    if not old_ids:
        return 0

    await session.execute(
        delete(NoteRevision).where(NoteRevision.id.in_(old_ids))
    )
    await session.commit()

    logger.debug(
        "vault.revisions prune note=%s deleted=%d kept=%d",
        note_id,
        len(old_ids),
        limit,
    )
    return len(old_ids)


async def get_revision_history(
    session: AsyncSession,
    user_id: uuid.UUID,
    note_id: uuid.UUID,
    limit: int = DEFAULT_HISTORY_LIMIT,
) -> list[NoteRevision]:
    """List revisions for *note_id*, newest-first, scoped to *user_id*.

    The ``user_id`` filter is load-bearing security — see module
    docstring. A caller must pass the authenticated user's id; if
    the note belongs to someone else the result is an empty list,
    not another user's history.
    """
    if limit <= 0:
        return []
    stmt = (
        select(NoteRevision)
        .where(
            NoteRevision.note_id == note_id,
            NoteRevision.user_id == user_id,
        )
        .order_by(NoteRevision.revision_num.desc())
        .limit(limit)
    )
    rows = (await session.execute(stmt)).scalars().all()
    return list(rows)


async def get_revision(
    session: AsyncSession,
    user_id: uuid.UUID,
    note_id: uuid.UUID,
    revision_num: int,
) -> NoteRevision | None:
    """Fetch a single revision, scoped to *user_id*. ``None`` if missing.

    Caller is expected to translate ``None`` into whatever error the
    surface uses (``RevisionNotFound`` in the repository layer). The
    user_id filter collapses missing and cross-user into the same
    result so the caller can't distinguish the two.
    """
    stmt = select(NoteRevision).where(
        NoteRevision.note_id == note_id,
        NoteRevision.user_id == user_id,
        NoteRevision.revision_num == revision_num,
    )
    return (await session.execute(stmt)).scalars().first()


__all__ = [
    "snapshot_revision",
    "prune_revisions",
    "get_revision_history",
    "get_revision",
    "DEFAULT_HISTORY_LIMIT",
]
