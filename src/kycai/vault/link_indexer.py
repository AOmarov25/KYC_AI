"""Wikilink resolver + indexer (Phase 10B).

Runs after a note is committed to maintain the ``note_links`` table:
parses the new body for ``[[wikilinks]]``, resolves each one to a
target note owned by the same user (or flags it broken), and swaps the
old outgoing-link rows for the new set in one transaction.

Design notes
------------
* **Delete-then-insert** instead of diff-and-patch. Wikilinks per note
  are typically a handful; the delete pays for itself in code clarity.
* **Strict user scoping.** Target resolution runs against
  ``UserNote.user_id = note.user_id`` only. The FK on ``note_links``
  isn't enough — a crafted ``[[...]]`` must never resolve to another
  user's note id, even transiently between commits.
* **Dedupe at write time.** ``uq_note_links_source_slug`` enforces one
  row per (source, slug) pair. The parser emits links in source order
  and we keep the FIRST occurrence (its ``display_text``) — matching
  Obsidian's behaviour where the earliest form wins for rendering.
* **Non-blocking for the caller.** Callers (repository ``create_note``
  / ``update_note``) invoke this AFTER the primary DB commit; a failure
  here leaves the note intact and a subsequent edit retries the index.
"""

from __future__ import annotations

import logging
import uuid

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from kycai.db.models import NoteLink, UserNote
from kycai.vault.wikilinks import parse_wikilinks

logger = logging.getLogger(__name__)


async def reindex_links(
    session: AsyncSession, note: UserNote, body: str
) -> dict[str, int]:
    """Replace the outgoing-link set of *note* with what *body* contains.

    Parameters
    ----------
    session
        Active async session. This function commits on its own.
    note
        The just-written ``UserNote``. Must have ``id`` and ``user_id``
        populated. The function does not mutate the row.
    body
        New markdown body of the note. May be empty.

    Returns
    -------
    dict
        Counts for metric/telemetry:
        ``{"parsed", "resolved", "broken", "inserted"}``.
    """
    summary = {"parsed": 0, "resolved": 0, "broken": 0, "inserted": 0}

    parsed = parse_wikilinks(body)
    summary["parsed"] = len(parsed)

    # Drop old links unconditionally — even when *parsed* is empty, we
    # want to clean up links that were removed in this edit.
    await session.execute(
        delete(NoteLink).where(NoteLink.source_note_id == note.id)
    )

    if not parsed:
        await session.commit()
        return summary

    # Resolve target slugs against this user's note set only. Lookup is
    # one round trip; 100 candidate slugs is cheap even on cold cache.
    target_slugs = {link.target_slug for link in parsed}
    slug_rows = (
        await session.execute(
            select(UserNote.id, UserNote.slug).where(
                UserNote.user_id == note.user_id,
                UserNote.deleted_at.is_(None),
                UserNote.slug.in_(target_slugs),
            )
        )
    ).all()
    slug_to_id: dict[str, uuid.UUID] = {row.slug: row.id for row in slug_rows}

    # Dedupe in source order — the first occurrence's display_text wins,
    # matching the unique constraint at the DB.
    seen: set[str] = set()
    to_insert: list[NoteLink] = []
    for link in parsed:
        if link.target_slug in seen:
            continue
        seen.add(link.target_slug)

        target_id = slug_to_id.get(link.target_slug)
        is_broken = target_id is None
        if is_broken:
            summary["broken"] += 1
        else:
            summary["resolved"] += 1

        to_insert.append(
            NoteLink(
                user_id=note.user_id,
                source_note_id=note.id,
                target_slug=link.target_slug,
                target_note_id=target_id,
                display_text=link.display_text,
                is_broken=is_broken,
            )
        )

    session.add_all(to_insert)
    await session.commit()
    summary["inserted"] = len(to_insert)

    logger.debug(
        "vault.links reindex note=%s parsed=%d resolved=%d broken=%d",
        note.id,
        summary["parsed"],
        summary["resolved"],
        summary["broken"],
    )
    return summary


__all__ = ["reindex_links"]
