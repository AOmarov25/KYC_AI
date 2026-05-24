"""Public REST API: wikilink graph endpoints (Phase 11B Commit 9).

Endpoints
---------
GET /api/v1/notes/{id}/backlinks  — notes that link TO this one
GET /api/v1/notes/{id}/outgoing   — wikilinks emitted FROM this note
GET /api/v1/links/broken          — all broken links for the user

Thin wrapper over :mod:`kycai.vault.link_queries` (Phase 10B). Every
query is user-scoped at the SQL layer; the router resolves the target
note via ``repo.get_note_by_slug_or_id`` first so cross-user ids 404
before any link query runs.

"Broken" = ``target_note_id IS NULL``. Outgoing links returned here
can be either resolved (pointing at a live note) or broken (orphan
reference to a slug that doesn't exist).
"""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Header, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from kycai.api.v1._deps import authorize
from kycai.db.models import NoteLink
from kycai.vault.link_queries import get_backlinks, get_broken_links

router = APIRouter(tags=["vault-links"])


# ── Pydantic models ──────────────────────────────────────────────────────────


class BacklinkNote(BaseModel):
    """A note that links to the target."""

    id: UUID
    slug: str
    title: str


class BacklinksResponse(BaseModel):
    note_id: UUID
    backlinks: list[BacklinkNote]
    total: int


class OutgoingLink(BaseModel):
    id: UUID
    target_slug: str
    target_note_id: UUID | None
    display_text: str | None
    is_broken: bool


class OutgoingResponse(BaseModel):
    note_id: UUID
    outgoing: list[OutgoingLink]
    total: int


class BrokenLink(BaseModel):
    id: UUID
    source_note_id: UUID
    target_slug: str
    display_text: str | None


class BrokenLinksResponse(BaseModel):
    broken: list[BrokenLink]
    total: int


# ── endpoints ────────────────────────────────────────────────────────────────


@router.get("/notes/{identifier}/backlinks", response_model=BacklinksResponse)
async def list_backlinks(
    identifier: str,
    request: Request,
    authorization: str | None = Header(default=None),
) -> BacklinksResponse:
    ctx = await authorize(
        request, authorization, required_scopes={"vault:read"}
    )
    try:
        # get_note_by_slug_or_id is user-scoped → cross-user probe 404s
        # before we ever run the backlink query.
        note = await ctx.repo.get_note_by_slug_or_id(
            user_id=ctx.user.id,
            identifier=identifier,
        )
        rows = await get_backlinks(
            ctx.session, user_id=ctx.user.id, note_id=note.id
        )
        return BacklinksResponse(
            note_id=note.id,
            backlinks=[
                BacklinkNote(id=r.id, slug=r.slug, title=r.title) for r in rows
            ],
            total=len(rows),
        )
    finally:
        await ctx.session.close()


@router.get("/notes/{identifier}/outgoing", response_model=OutgoingResponse)
async def list_outgoing(
    identifier: str,
    request: Request,
    authorization: str | None = Header(default=None),
) -> OutgoingResponse:
    ctx = await authorize(
        request, authorization, required_scopes={"vault:read"}
    )
    try:
        note = await ctx.repo.get_note_by_slug_or_id(
            user_id=ctx.user.id,
            identifier=identifier,
        )
        # Belt-and-braces: filter by user_id as well as source_note_id
        # (the FK covers it, but the pattern in link_queries.py is
        # defence-in-depth against a caller mixing ids).
        stmt = (
            select(NoteLink)
            .where(
                NoteLink.source_note_id == note.id,
                NoteLink.user_id == ctx.user.id,
            )
            .order_by(NoteLink.target_slug)
        )
        rows = list((await ctx.session.execute(stmt)).scalars().all())
        return OutgoingResponse(
            note_id=note.id,
            outgoing=[
                OutgoingLink(
                    id=r.id,
                    target_slug=r.target_slug,
                    target_note_id=r.target_note_id,
                    display_text=r.display_text,
                    is_broken=bool(r.is_broken),
                )
                for r in rows
            ],
            total=len(rows),
        )
    finally:
        await ctx.session.close()


@router.get("/links/broken", response_model=BrokenLinksResponse)
async def list_broken_links(
    request: Request,
    authorization: str | None = Header(default=None),
    limit: int | None = Query(default=None, ge=1, le=500),
) -> BrokenLinksResponse:
    ctx = await authorize(
        request, authorization, required_scopes={"vault:read"}
    )
    try:
        rows = await get_broken_links(
            ctx.session, user_id=ctx.user.id, limit=limit
        )
        return BrokenLinksResponse(
            broken=[
                BrokenLink(
                    id=r.id,
                    source_note_id=r.source_note_id,
                    target_slug=r.target_slug,
                    display_text=r.display_text,
                )
                for r in rows
            ],
            total=len(rows),
        )
    finally:
        await ctx.session.close()
