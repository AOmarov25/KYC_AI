"""Public REST API: ``/api/v1/search`` (Phase 11B Commit 7).

Hybrid search endpoint. Delegates to
:func:`kycai.vault.search.hybrid_search` (Phase 8B) which combines
semantic (pgvector cosine distance) + lexical (Postgres tsquery) via
Reciprocal Rank Fusion. The router:

1. Runs the same auth + rate-limit prefix as /api/v1/notes.
2. Calls ``hybrid_search(session, user_id=auth.user_id, q, top_k)``.
3. Consumes vault_api.tpd tokens (``len(query) + 200``) — a rough
   estimate that covers the embedding cost + query overhead. See the
   Phase 11 brief: LiteLLM's own ``tpm_limit`` also applies
   downstream, they stack naturally.
4. Serialises each ``SearchResult`` into a ``SearchItem`` Pydantic
   model with a short snippet from the chunk body.

Security: ``hybrid_search`` filters on ``nc.user_id = :user_id``. A
cross-user query can't leak another user's chunks even if the text
matches.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, Field

from kycai.api.v1._deps import authorize
from kycai.observability.api_v1_metrics import observe_tokens_consumed
from kycai.rate_limit.limiter import (
    consume_vault_api_tokens,
    subject_id_from_auth,
)
from kycai.vault.search import hybrid_search

router = APIRouter(prefix="/search", tags=["vault-search"])


# Snippet chars — keep short enough that a big result list stays under
# a couple of KB per response. Chunks come from indexer.chunker which
# caps at ~500 chars, so this truncates anyway on longer snippets.
_SNIPPET_MAX = 240


class SearchItem(BaseModel):
    note_id: UUID
    slug: str
    title: str
    snippet: str
    score: float
    semantic_rank: int | None = None
    lexical_rank: int | None = None
    heading_path: list[str] = Field(default_factory=list)


class SearchResponse(BaseModel):
    query: str
    total: int
    results: list[SearchItem]


def _snippet(text: str) -> str:
    s = text.strip().replace("\n", " ")
    if len(s) <= _SNIPPET_MAX:
        return s
    return s[: _SNIPPET_MAX - 1] + "…"


@router.get("", response_model=SearchResponse)
async def search(
    request: Request,
    q: str,
    top_k: int = 10,
    authorization: str | None = Header(default=None),
) -> SearchResponse:
    """Hybrid search across the authenticated user's vault.

    Empty query → 400 invalid_query. ``top_k`` is clamped to [1, 50]
    by the repo layer; we also reject top_k<1 here to surface the
    error early.
    """
    if not q or not q.strip():
        raise HTTPException(status_code=400, detail="empty_query")
    if top_k < 1:
        raise HTTPException(status_code=400, detail="invalid_top_k")
    if top_k > 50:
        top_k = 50

    ctx = await authorize(
        request, authorization, required_scopes={"vault:read"}
    )
    try:
        results = await hybrid_search(
            session=ctx.session,
            user_id=ctx.user.id,
            query=q,
            top_k=top_k,
            tier=str(ctx.user.plan),
        )

        # Token budget accounting — rough estimate. Real embedding cost
        # is per-query (one embedding call) regardless of top_k, and
        # downstream LiteLLM applies its own limits.
        sub_type, sub_id = subject_id_from_auth(ctx.auth)
        tokens = len(q) + 200
        plan = str(ctx.user.plan)
        await consume_vault_api_tokens(ctx.redis, sub_id, sub_type, plan, tokens)
        observe_tokens_consumed(path="/api/v1/search", tier=plan, tokens=tokens)

        items = [
            SearchItem(
                note_id=r.note_id,
                slug=r.note_slug,
                title=r.note_title,
                snippet=_snippet(r.chunk_content),
                score=r.score,
                semantic_rank=r.semantic_rank,
                lexical_rank=r.lexical_rank,
                heading_path=list(r.heading_path or []),
            )
            for r in results
        ]
        return SearchResponse(query=q, total=len(items), results=items)
    finally:
        await ctx.session.close()
