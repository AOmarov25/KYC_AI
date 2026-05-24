"""Public REST API: ``/api/v1/notes`` (Phase 11B Commit 6).

Thin CRUD wrapper over :class:`kycai.vault.repository.VaultRepository`.
The router is deliberately small: parse the request, call the repo,
serialise the response. All security, tier gating, quota checks, and
rate limiting happen in the dependency chain (see ``_deps.py``) or
in the repo itself, so this file reads like a contract, not logic.

Endpoints
---------
* ``GET    /api/v1/notes``                  — list user's notes
* ``POST   /api/v1/notes``                  — create note
* ``GET    /api/v1/notes/{id_or_slug}``     — read note (metadata + body)
* ``PATCH  /api/v1/notes/{id_or_slug}``     — replace body
* ``POST   /api/v1/notes/{id_or_slug}/append`` — append text
* ``DELETE /api/v1/notes/{id_or_slug}``     — soft delete

Security
--------
Every call is user-scoped inside the repo. ``get_note_by_slug_or_id``
filters by ``user_id`` so a cross-user ``id_or_slug`` returns
``NoteNotFound`` → 404 (not 403), matching the brief's rule of "don't
leak existence". ``VaultFeatureDisabled`` (tier gate) returns 403 with
a distinct code so the client can surface an upgrade prompt.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Header, Request, status
from pydantic import BaseModel, Field

from kycai.api.v1._deps import authorize

router = APIRouter(prefix="/notes", tags=["vault-notes"])


# ── Pydantic models ──────────────────────────────────────────────────────────


class NoteCreate(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    body: str = Field(default="", max_length=500_000)
    tags: list[str] = Field(default_factory=list, max_length=20)
    folder: str | None = Field(default=None, max_length=100)


class NoteUpdate(BaseModel):
    body: str = Field(max_length=500_000)
    expected_revision: int = Field(ge=1)


class NoteAppend(BaseModel):
    text: str = Field(min_length=1, max_length=500_000)
    expected_revision: int = Field(ge=1)


class NoteResponse(BaseModel):
    id: UUID
    slug: str
    title: str
    body: str
    tags: list[str]
    folder: str | None
    revision: int
    created_at: datetime
    updated_at: datetime
    size_bytes: int


class NoteListItem(BaseModel):
    """Listing projection — omits the body so list responses stay small."""

    id: UUID
    slug: str
    title: str
    tags: list[str]
    folder: str | None
    revision: int
    created_at: datetime
    updated_at: datetime
    size_bytes: int


class NoteListResponse(BaseModel):
    notes: list[NoteListItem]
    page: int
    page_size: int
    total: int


class NoteDeletedResponse(BaseModel):
    id: UUID
    deleted: bool = True


# ── helpers ──────────────────────────────────────────────────────────────────


def _note_list_item(note) -> NoteListItem:
    return NoteListItem(
        id=note.id,
        slug=note.slug,
        title=note.title,
        tags=list(note.tags or []),
        folder=note.folder,
        revision=note.revision,
        created_at=note.created_at,
        updated_at=note.updated_at,
        size_bytes=note.size_bytes,
    )


def _note_response(note, body: str) -> NoteResponse:
    return NoteResponse(
        id=note.id,
        slug=note.slug,
        title=note.title,
        body=body,
        tags=list(note.tags or []),
        folder=note.folder,
        revision=note.revision,
        created_at=note.created_at,
        updated_at=note.updated_at,
        size_bytes=note.size_bytes,
    )


# ── endpoints ────────────────────────────────────────────────────────────────


@router.get("", response_model=NoteListResponse)
async def list_notes(
    request: Request,
    authorization: str | None = Header(default=None),
    page: int = 1,
    page_size: int = 20,
    folder: str | None = None,
) -> NoteListResponse:
    """List the authenticated user's notes (live, non-deleted).

    ``folder`` query param: omit for all notes; pass an empty string
    to filter to inbox (folder IS NULL); any other string matches
    exactly (caller is expected to have normalised it).
    """
    ctx = await authorize(
        request, authorization, required_scopes={"vault:read"}
    )
    try:
        # Repo's list_notes takes a positional sentinel for "all folders"
        # so we only pass folder= when the caller explicitly filtered.
        # folder=None (query param omitted)  → no filter (all folders)
        # folder=""                          → inbox only (folder IS NULL)
        # folder="work"                      → exact folder match
        if folder is None:
            notes, total = await ctx.repo.list_notes(
                user_id=ctx.user.id,
                page=page,
                page_size=page_size,
            )
        else:
            normalised: str | None = None if folder == "" else folder
            notes, total = await ctx.repo.list_notes(
                user_id=ctx.user.id,
                page=page,
                page_size=page_size,
                folder=normalised,
            )
        return NoteListResponse(
            notes=[_note_list_item(n) for n in notes],
            page=page if page >= 1 else 1,
            page_size=page_size if 1 <= page_size <= 100 else 20,
            total=total,
        )
    finally:
        await ctx.session.close()


@router.post("", response_model=NoteResponse, status_code=status.HTTP_201_CREATED)
async def create_note(
    payload: NoteCreate,
    request: Request,
    authorization: str | None = Header(default=None),
) -> NoteResponse:
    ctx = await authorize(
        request, authorization, required_scopes={"vault:write"}
    )
    try:
        note = await ctx.repo.create_note(
            user_id=ctx.user.id,
            telegram_id=int(ctx.user.telegram_id or 0),
            title=payload.title,
            body=payload.body,
            tags=payload.tags,
            plan=str(ctx.user.plan),
            folder=payload.folder,
        )
        return _note_response(note, payload.body)
    finally:
        await ctx.session.close()


@router.get("/{identifier}", response_model=NoteResponse)
async def get_note(
    identifier: str,
    request: Request,
    authorization: str | None = Header(default=None),
) -> NoteResponse:
    ctx = await authorize(
        request, authorization, required_scopes={"vault:read"}
    )
    try:
        note, content = await ctx.repo.read_note_file(
            user_id=ctx.user.id,
            telegram_id=int(ctx.user.telegram_id or 0),
            identifier=identifier,
        )
        return _note_response(note, content.body)
    finally:
        await ctx.session.close()


@router.patch("/{identifier}", response_model=NoteResponse)
async def update_note(
    identifier: str,
    payload: NoteUpdate,
    request: Request,
    authorization: str | None = Header(default=None),
) -> NoteResponse:
    ctx = await authorize(
        request, authorization, required_scopes={"vault:write"}
    )
    try:
        note = await ctx.repo.update_note(
            user_id=ctx.user.id,
            telegram_id=int(ctx.user.telegram_id or 0),
            identifier=identifier,
            new_body=payload.body,
            expected_revision=payload.expected_revision,
            plan=str(ctx.user.plan),
        )
        return _note_response(note, payload.body)
    finally:
        await ctx.session.close()


@router.post("/{identifier}/append", response_model=NoteResponse)
async def append_note(
    identifier: str,
    payload: NoteAppend,
    request: Request,
    authorization: str | None = Header(default=None),
) -> NoteResponse:
    """Append text to an existing note.

    Implemented on top of update_note so optimistic locking, pre-update
    snapshots, RAG/link reindex and revision pruning all still apply.
    The caller passes the current revision; the server reads the note
    body (via read_note_file) and writes body + "\n" + text.
    """
    ctx = await authorize(
        request, authorization, required_scopes={"vault:write"}
    )
    try:
        _, content = await ctx.repo.read_note_file(
            user_id=ctx.user.id,
            telegram_id=int(ctx.user.telegram_id or 0),
            identifier=identifier,
        )
        new_body = content.body
        if new_body and not new_body.endswith("\n"):
            new_body += "\n"
        new_body += payload.text

        note = await ctx.repo.update_note(
            user_id=ctx.user.id,
            telegram_id=int(ctx.user.telegram_id or 0),
            identifier=identifier,
            new_body=new_body,
            expected_revision=payload.expected_revision,
            plan=str(ctx.user.plan),
        )
        return _note_response(note, new_body)
    finally:
        await ctx.session.close()


@router.delete("/{identifier}", response_model=NoteDeletedResponse)
async def delete_note(
    identifier: str,
    request: Request,
    authorization: str | None = Header(default=None),
) -> NoteDeletedResponse:
    ctx = await authorize(
        request, authorization, required_scopes={"vault:write"}
    )
    try:
        note = await ctx.repo.get_note_by_slug_or_id(
            user_id=ctx.user.id,
            identifier=identifier,
        )
        await ctx.repo.delete_note(
            user_id=ctx.user.id,
            telegram_id=int(ctx.user.telegram_id or 0),
            identifier=identifier,
            hard=False,
            plan=str(ctx.user.plan),
        )
        return NoteDeletedResponse(id=note.id, deleted=True)
    finally:
        await ctx.session.close()
