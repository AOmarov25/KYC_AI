"""Public REST API: /api/v1/notes/{id}/revisions (Phase 11B Commit 10).

Endpoints
---------
GET  /api/v1/notes/{id}/revisions              — list recent revisions
GET  /api/v1/notes/{id}/revisions/{rev}        — fetch specific revision
POST /api/v1/notes/{id}/rollback/{rev}         — rollback (creates new rev)

Thin wrapper over VaultRepository.list_revisions / get_revision_snapshot
/ rollback_to_revision (Phase 10C). The repo enforces:
* user_id scoping on both the note lookup and the revision rows;
* tier-bounded pruning after rollback (rollback_to_revision internally
  calls update_note → _maybe_prune_revisions).

A rollback is itself a mutating operation so it goes through
``update_note`` under the hood — optimistic locking, revision
snapshot capture, RAG/link reindex, and per-tier pruning all apply.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Header, Query, Request
from pydantic import BaseModel, Field

from kycai.api.v1._deps import authorize

router = APIRouter(tags=["vault-revisions"])


# ── Pydantic models ──────────────────────────────────────────────────────────


class RevisionSummary(BaseModel):
    id: UUID
    revision_num: int
    title: str
    folder: str | None
    size_bytes: int
    created_at: datetime


class RevisionsListResponse(BaseModel):
    note_id: UUID
    current_revision: int
    revisions: list[RevisionSummary]
    total: int


class RevisionDetail(BaseModel):
    id: UUID
    note_id: UUID
    revision_num: int
    title: str
    body: str
    tags: list[str]
    folder: str | None
    size_bytes: int
    created_at: datetime


class RolledBackResponse(BaseModel):
    note_id: UUID
    rollback_from: int = Field(
        description="Revision number whose body was restored onto the note."
    )
    new_current_revision: int = Field(
        description="Post-rollback revision counter (always > the previous one)."
    )
    updated_at: datetime


# ── endpoints ────────────────────────────────────────────────────────────────


@router.get("/notes/{identifier}/revisions", response_model=RevisionsListResponse)
async def list_revisions(
    identifier: str,
    request: Request,
    authorization: str | None = Header(default=None),
    limit: int = Query(default=50, ge=1, le=1000),
) -> RevisionsListResponse:
    ctx = await authorize(
        request, authorization, required_scopes={"vault:read"}
    )
    try:
        note, revs = await ctx.repo.list_revisions(
            user_id=ctx.user.id,
            identifier=identifier,
            limit=limit,
        )
        return RevisionsListResponse(
            note_id=note.id,
            current_revision=note.revision,
            revisions=[
                RevisionSummary(
                    id=r.id,
                    revision_num=r.revision_num,
                    title=r.title,
                    folder=r.folder,
                    size_bytes=r.size_bytes,
                    created_at=r.created_at,
                )
                for r in revs
            ],
            total=len(revs),
        )
    finally:
        await ctx.session.close()


@router.get(
    "/notes/{identifier}/revisions/{revision_num}", response_model=RevisionDetail
)
async def get_revision(
    identifier: str,
    revision_num: int,
    request: Request,
    authorization: str | None = Header(default=None),
) -> RevisionDetail:
    ctx = await authorize(
        request, authorization, required_scopes={"vault:read"}
    )
    try:
        note, rev = await ctx.repo.get_revision_snapshot(
            user_id=ctx.user.id,
            identifier=identifier,
            revision_num=revision_num,
        )
        return RevisionDetail(
            id=rev.id,
            note_id=note.id,
            revision_num=rev.revision_num,
            title=rev.title,
            body=rev.body,
            tags=list(rev.tags or []),
            folder=rev.folder,
            size_bytes=rev.size_bytes,
            created_at=rev.created_at,
        )
    finally:
        await ctx.session.close()


@router.post(
    "/notes/{identifier}/rollback/{revision_num}", response_model=RolledBackResponse
)
async def rollback_revision(
    identifier: str,
    revision_num: int,
    request: Request,
    authorization: str | None = Header(default=None),
) -> RolledBackResponse:
    """Rollback the note's body to ``revision_num``.

    Internally implemented as an ``update_note`` whose payload is the
    target revision's body, so all normal-edit invariants apply
    (optimistic lock, pre-rollback snapshot captured, RAG/link reindex,
    per-tier revision pruning). The note's revision counter bumps
    monotonically — rolling back to rev 3 does NOT reset the counter
    to 3, it increments to current + 1 and records "this snapshot =
    pre-rollback body", so forward-rollback stays possible.
    """
    ctx = await authorize(
        request, authorization, required_scopes={"vault:write"}
    )
    try:
        note = await ctx.repo.rollback_to_revision(
            user_id=ctx.user.id,
            telegram_id=int(ctx.user.telegram_id or 0),
            identifier=identifier,
            revision_num=revision_num,
            plan=str(ctx.user.plan),
        )
        return RolledBackResponse(
            note_id=note.id,
            rollback_from=revision_num,
            new_current_revision=note.revision,
            updated_at=note.updated_at,
        )
    finally:
        await ctx.session.close()
