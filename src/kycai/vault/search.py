"""Hybrid search over the vault — Phase 8B.

Combines semantic (pgvector cosine) and lexical (Postgres tsvector +
``ts_rank_cd``) candidate lists via Reciprocal Rank Fusion, then
reranks with three boosts:

* **Title match** — a quick-and-dirty substring check; catches cases where
  the user types the note title rather than a phrase from inside it.
* **Tag match** — symmetric substring check on the normalised tag list.
* **Recency decay** — an exponential half-life of 30 days to favour
  recent notes without burying older ones entirely.

User isolation is enforced in the SQL (``user_id = :user_id``) and not
relied upon in Python — cross-user leakage is not representable here.

If embedding the query fails (service down, timeout) we fall back to
lexical-only. Better a degraded result than a missing answer.
"""

from __future__ import annotations

import logging
import math
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.types import Uuid

from kycai.vault.indexer import _embed_batch
from kycai.vault.metrics import (
    vault_search_empty_results_total,
    vault_search_latency_seconds,
    vault_search_result_count,
    vault_search_top_score,
)

logger = logging.getLogger(__name__)


@dataclass
class SearchResult:
    note_id: uuid.UUID
    note_title: str
    note_slug: str
    note_tags: list[str]
    chunk_id: uuid.UUID
    chunk_content: str
    heading_path: list[str]
    score: float
    semantic_rank: int | None = None
    lexical_rank: int | None = None


RRF_K = 60
TITLE_BOOST = 0.1
TAG_BOOST = 0.05
RECENCY_HALF_LIFE_DAYS = 30


def _vector_literal(vec: list[float]) -> str:
    """Format a list of floats as the pgvector textual representation."""
    return "[" + ",".join(f"{x:.8f}" for x in vec) + "]"


async def hybrid_search(
    session: AsyncSession,
    user_id: uuid.UUID,
    query: str,
    top_k: int = 5,
    semantic_candidates: int = 15,
    lexical_candidates: int = 15,
    tier: str = "unknown",
) -> list[SearchResult]:
    """Hybrid search over a single user's vault. See module docstring.

    If both candidate sets are empty, returns ``[]``. The upper bound on
    the result list is ``top_k`` — we over-fetch 2×top_k candidates for
    boost-reranking then trim.

    *tier* is used only for Prometheus labels.
    """
    if not query.strip():
        return []
    if top_k < 1:
        top_k = 1
    start = time.perf_counter()
    final_results: list[SearchResult] = []
    has_semantic = False

    # ── Semantic candidates ──────────────────────────────────────────────────
    semantic_results: dict[uuid.UUID, int] = {}
    query_vec: list[float] | None = None
    try:
        embeddings = await _embed_batch([query])
        query_vec = embeddings[0]
        has_semantic = True
    except Exception as e:
        logger.warning(
            "hybrid_search: semantic embedding failed (%s); lexical-only", e
        )

    if query_vec:
        sem_q = text(
            """
            SELECT nc.id AS chunk_id
            FROM note_chunks nc
            JOIN user_notes un ON un.id = nc.note_id
            WHERE nc.user_id = :user_id
              AND nc.is_tombstoned = FALSE
              AND un.deleted_at IS NULL
            ORDER BY nc.embedding <=> CAST(:qvec AS vector)
            LIMIT :limit
            """
        )
        rows = (
            await session.execute(
                sem_q,
                {
                    "user_id": user_id,
                    "qvec": _vector_literal(query_vec),
                    "limit": semantic_candidates,
                },
            )
        ).fetchall()
        for i, row in enumerate(rows, start=1):
            semantic_results[row.chunk_id] = i

    # ── Lexical candidates (BM25-ish via ts_rank_cd) ─────────────────────────
    lexical_results: dict[uuid.UUID, int] = {}
    lex_q = text(
        """
        SELECT nc.id AS chunk_id
        FROM note_chunks nc
        JOIN user_notes un ON un.id = nc.note_id
        WHERE nc.user_id = :user_id
          AND nc.is_tombstoned = FALSE
          AND un.deleted_at IS NULL
          AND nc.content_tsv @@ plainto_tsquery('simple', :query)
        ORDER BY ts_rank_cd(nc.content_tsv, plainto_tsquery('simple', :query)) DESC
        LIMIT :limit
        """
    )
    rows = (
        await session.execute(
            lex_q,
            {
                "user_id": user_id,
                "query": query,
                "limit": lexical_candidates,
            },
        )
    ).fetchall()
    for i, row in enumerate(rows, start=1):
        lexical_results[row.chunk_id] = i

    # ── RRF fusion ───────────────────────────────────────────────────────────
    all_chunks = set(semantic_results) | set(lexical_results)
    if not all_chunks:
        _record_search_metrics(tier, has_semantic, start, 0, None)
        return []

    fused_scores: dict[uuid.UUID, float] = {}
    for chunk_id in all_chunks:
        score = 0.0
        if chunk_id in semantic_results:
            score += 1.0 / (RRF_K + semantic_results[chunk_id])
        if chunk_id in lexical_results:
            score += 1.0 / (RRF_K + lexical_results[chunk_id])
        fused_scores[chunk_id] = score

    # Over-fetch a bit for boost-reranking; boosts can flip neighbours.
    sorted_chunks = sorted(fused_scores.items(), key=lambda x: x[1], reverse=True)
    candidate_ids = [c[0] for c in sorted_chunks[: top_k * 2]]
    if not candidate_ids:
        _record_search_metrics(tier, has_semantic, start, 0, None)
        return []

    detail_q = text(
        """
        SELECT nc.id AS chunk_id, nc.content, nc.heading_path,
               un.id AS note_id, un.title, un.slug, un.tags, un.updated_at
        FROM note_chunks nc
        JOIN user_notes un ON un.id = nc.note_id
        WHERE nc.id = ANY(:ids)
          AND nc.user_id = :user_id
        """
    ).bindparams(bindparam("ids", type_=ARRAY(Uuid())))
    detail_rows = (
        await session.execute(
            detail_q,
            {"ids": candidate_ids, "user_id": user_id},
        )
    ).fetchall()

    query_lower = query.lower()
    now = datetime.now(timezone.utc)

    results: list[SearchResult] = []
    for row in detail_rows:
        base = fused_scores[row.chunk_id]
        title = row.title or ""
        tags: list[str] = row.tags or []

        if query_lower and query_lower in title.lower():
            base += TITLE_BOOST

        tags_lower = [t.lower() for t in tags]
        if any(query_lower in t or t in query_lower for t in tags_lower):
            base += TAG_BOOST

        updated_at = row.updated_at
        if updated_at is not None:
            if updated_at.tzinfo is None:
                updated_at = updated_at.replace(tzinfo=timezone.utc)
            age_days = max(0.0, (now - updated_at).total_seconds() / 86400)
            base *= math.exp(-math.log(2) * age_days / RECENCY_HALF_LIFE_DAYS)

        results.append(
            SearchResult(
                note_id=row.note_id,
                note_title=title,
                note_slug=row.slug,
                note_tags=tags,
                chunk_id=row.chunk_id,
                chunk_content=row.content,
                heading_path=row.heading_path or [],
                score=base,
                semantic_rank=semantic_results.get(row.chunk_id),
                lexical_rank=lexical_results.get(row.chunk_id),
            )
        )

    results.sort(key=lambda r: r.score, reverse=True)
    final_results = results[:top_k]
    top_score = final_results[0].score if final_results else None
    _record_search_metrics(tier, has_semantic, start, len(final_results), top_score)
    return final_results


def _record_search_metrics(
    tier: str,
    has_semantic: bool,
    start: float,
    result_count: int,
    top_score: float | None,
) -> None:
    elapsed = time.perf_counter() - start
    vault_search_latency_seconds.labels(
        tier=tier, has_semantic=str(has_semantic).lower()
    ).observe(elapsed)
    vault_search_result_count.labels(tier=tier).observe(result_count)
    if result_count == 0:
        vault_search_empty_results_total.labels(tier=tier).inc()
    elif top_score is not None:
        vault_search_top_score.labels(tier=tier).observe(top_score)


__all__ = ["SearchResult", "hybrid_search"]
