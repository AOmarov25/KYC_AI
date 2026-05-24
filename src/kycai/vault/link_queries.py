"""Read-side queries over the wikilinks graph (Phase 10B).

Separated from :mod:`kycai.vault.link_indexer` because this module is
purely read-through plus the auto-resolve-on-create hook: it doesn't
parse, doesn't write new outgoing links, and doesn't need the
parsing dependency chain. The split keeps the indexer unit tests
focused on delete/insert semantics and this module's tests on the
reverse lookup + broken-link repair invariants.

Every query MUST filter on ``user_id``. Even for functions that take
a ``note_id`` (which is already user-scoped by the FK), the extra
``user_id`` check is defence-in-depth against a caller passing an id
they don't own.
"""

from __future__ import annotations

import logging
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kycai.db.models import NoteLink, UserNote

logger = logging.getLogger(__name__)


async def get_backlinks(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    note_id: uuid.UUID,
) -> list[UserNote]:
    """Return every note that currently links TO *note_id*.

    Scoped to *user_id* — a target note id is already user-specific by
    construction, but carrying the scope through keeps the SQL immune
    to a future caller mixing ids across tenants.

    Soft-deleted source notes are excluded so the UI doesn't surface
    backlinks from trashed notes.
    """
    stmt = (
        select(UserNote)
        .join(NoteLink, NoteLink.source_note_id == UserNote.id)
        .where(
            NoteLink.target_note_id == note_id,
            NoteLink.user_id == user_id,
            UserNote.user_id == user_id,
            UserNote.deleted_at.is_(None),
        )
        .order_by(UserNote.updated_at.desc())
    )
    result = await session.execute(stmt)
    return list(result.scalars().all())


async def get_broken_links(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    limit: int | None = None,
) -> list[NoteLink]:
    """Return all broken links owned by *user_id*.

    Broken = ``target_note_id IS NULL`` (the authoritative signal;
    ``is_broken`` is a denormalised mirror we keep for partial-index
    friendliness). Ordered by source's ``updated_at`` so the UI shows
    the most-recently-edited notes' broken links first.

    ``limit`` is an optional cap for the Telegram paginated view so
    a user with thousands of broken links doesn't stream them all.
    """
    stmt = (
        select(NoteLink)
        .join(UserNote, UserNote.id == NoteLink.source_note_id)
        .where(
            NoteLink.user_id == user_id,
            NoteLink.target_note_id.is_(None),
            UserNote.deleted_at.is_(None),
        )
        .order_by(UserNote.updated_at.desc())
    )
    if limit is not None:
        stmt = stmt.limit(limit)
    result = await session.execute(stmt)
    return list(result.scalars().all())


async def rebuild_broken_links_on_create(
    session: AsyncSession, new_note: UserNote
) -> int:
    """Resolve previously-broken links that match *new_note*'s slug.

    Called from ``VaultRepository.create_note`` right after the note is
    committed. If any existing link row has ``target_slug ==
    new_note.slug`` AND ``target_note_id IS NULL`` for the same user,
    point it at the new note and clear ``is_broken``. This is how
    "I deleted foo, then created foo again" silently restores the
    backlinks that were orphaned in between.

    Returns the number of rows updated — useful for metrics later.
    """
    stmt = select(NoteLink).where(
        NoteLink.user_id == new_note.user_id,
        NoteLink.target_slug == new_note.slug,
        NoteLink.target_note_id.is_(None),
    )
    result = await session.execute(stmt)
    rows = list(result.scalars().all())
    if not rows:
        return 0

    for row in rows:
        row.target_note_id = new_note.id
        row.is_broken = False

    await session.commit()
    logger.debug(
        "vault.links auto-resolved %d broken link(s) on create note=%s slug=%s",
        len(rows),
        new_note.id,
        new_note.slug,
    )
    return len(rows)


__all__ = [
    "get_backlinks",
    "get_broken_links",
    "rebuild_broken_links_on_create",
]
