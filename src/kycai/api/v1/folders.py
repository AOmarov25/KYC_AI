"""Public REST API: /api/v1/folders + /api/v1/notes/{id}/move (Phase 11B Commit 8).

Two endpoints share one router:

* ``GET  /api/v1/folders``               — enumerate the user's folders
                                           (including "inbox" for NULL).
* ``POST /api/v1/notes/{id}/move``       — move a note into a folder
                                           or back to inbox (``folder=null``).

The router registers without a prefix so these two different-shape
paths can live together; main.create_app mounts it under
``/api/v1``.

Folder name normalisation (lowercase, alnum + -/_, 1..100 chars) is
delegated to :func:`kycai.vault.folders.normalize_folder` — the
repo layer expects a pre-normalised value.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from kycai.api.v1._deps import authorize
from kycai.db.models import UserNote
from kycai.vault.folders import FolderError, INBOX_LABEL, normalize_folder

router = APIRouter(tags=["vault-folders"])


# ── Pydantic models ──────────────────────────────────────────────────────────


class FolderInfo(BaseModel):
    """One folder bucket.

    ``name`` is the concrete folder string or the literal ``"inbox"``
    sentinel (matching Phase 10A's ``display_folder`` convention) so
    response consumers don't have to special-case ``null``. The raw
    repo column is still ``NULL`` for inbox; the name here is purely a
    response-layer convenience.
    """

    name: str
    is_inbox: bool
    notes_count: int


class FoldersResponse(BaseModel):
    folders: list[FolderInfo]
    total_folders: int


class MoveNoteRequest(BaseModel):
    folder: str | None = Field(
        default=None,
        max_length=100,
        description="Target folder or null to move back to inbox.",
    )


class NoteMovedResponse(BaseModel):
    id: UUID
    folder: str | None
    updated_at: str


# ── endpoints ────────────────────────────────────────────────────────────────


@router.get("/folders", response_model=FoldersResponse)
async def list_folders(
    request: Request,
    authorization: str | None = Header(default=None),
) -> FoldersResponse:
    """Return per-folder note counts for the authenticated user.

    One row per distinct folder, plus a synthetic ``inbox`` row for
    any notes with ``folder IS NULL``. Only live (non-deleted) notes
    are counted. Folders with zero live notes are omitted — there's
    no "empty folder" concept in the schema (folder is a column,
    not a table).
    """
    ctx = await authorize(
        request, authorization, required_scopes={"vault:read"}
    )
    try:
        stmt = (
            select(UserNote.folder, func.count(UserNote.id))
            .where(
                UserNote.user_id == ctx.user.id,
                UserNote.deleted_at.is_(None),
            )
            .group_by(UserNote.folder)
        )
        rows = (await ctx.session.execute(stmt)).all()

        buckets: list[FolderInfo] = []
        for folder, count in rows:
            if folder is None:
                buckets.append(
                    FolderInfo(name=INBOX_LABEL, is_inbox=True, notes_count=int(count))
                )
            else:
                buckets.append(
                    FolderInfo(name=folder, is_inbox=False, notes_count=int(count))
                )

        # Sort: named folders alphabetical, inbox pinned last so UI
        # can render user-created folders first.
        buckets.sort(key=lambda b: (b.is_inbox, b.name))
        return FoldersResponse(folders=buckets, total_folders=len(buckets))
    finally:
        await ctx.session.close()


@router.post("/notes/{identifier}/move", response_model=NoteMovedResponse)
async def move_note(
    identifier: str,
    payload: MoveNoteRequest,
    request: Request,
    authorization: str | None = Header(default=None),
) -> NoteMovedResponse:
    """Move a note to ``folder`` (or ``null`` for inbox).

    The note must belong to the authenticated user — cross-user
    identifiers return 404 note_not_found via the vault error
    handler, matching notes GET/PATCH/DELETE behaviour.
    """
    ctx = await authorize(
        request, authorization, required_scopes={"vault:write"}
    )
    try:
        try:
            target = normalize_folder(payload.folder)
        except FolderError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        note = await ctx.repo.move_to_folder(
            user_id=ctx.user.id,
            identifier=identifier,
            new_folder=target,
        )
        return NoteMovedResponse(
            id=note.id,
            folder=note.folder,
            updated_at=note.updated_at.isoformat(),
        )
    finally:
        await ctx.session.close()
