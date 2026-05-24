"""RAG vector store — user-isolated upsert, search, and delete.

All operations MUST include WHERE user_id = :user_id to enforce tenant
isolation.  The Embedding model already exists (PR#2).
"""

from __future__ import annotations

import hashlib
import uuid
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from kycai.db.models import Embedding
from kycai.rag.embedder import embed_text


class RagStore:
    """Async CRUD layer over the embeddings table."""

    # ── write ─────────────────────────────────────────────────────────────────

    async def upsert(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        content: str,
        source: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> Embedding:
        """Insert or update an Embedding row for *user_id* + *content*.

        Uses SHA-256(content) as the deduplication key.
        """
        content_hash = hashlib.sha256(content.encode()).hexdigest()

        result = await session.execute(
            sa.select(Embedding).where(
                Embedding.user_id == user_id,
                Embedding.content_hash == content_hash,
            )
        )
        row = result.scalars().all()
        existing = row[0] if row else None

        vector = await embed_text(content)

        if existing is None:
            embedding = Embedding(
                user_id=user_id,
                content=content,
                content_hash=content_hash,
                embedding=vector,
                source=source,
                metadata_=metadata or {},
            )
            session.add(embedding)
        else:
            existing.content = content
            existing.embedding = vector
            existing.source = source
            existing.metadata_ = metadata or {}

        await session.commit()
        return existing or embedding  # type: ignore[return-value]

    # ── read ──────────────────────────────────────────────────────────────────

    async def search(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        query: str,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        """Return up to *limit* embeddings closest to *query* for *user_id*.

        Uses cosine distance via pgvector.  If no embeddings exist, returns [].
        """
        query_vec = await embed_text(query)

        stmt = (
            sa.select(Embedding)
            .where(Embedding.user_id == user_id)
            .order_by(Embedding.embedding.cosine_distance(query_vec))  # type: ignore[attr-defined]
            .limit(limit)
        )
        result = await session.execute(stmt)
        rows = result.scalars().all()

        return [
            {
                "content": r.content,
                "source": r.source,
                "metadata": r.metadata_,
            }
            for r in rows
        ]

    # ── delete ────────────────────────────────────────────────────────────────

    async def delete_all(self, session: AsyncSession, user_id: uuid.UUID) -> None:
        """Delete all embeddings belonging to *user_id*."""
        await session.execute(sa.delete(Embedding).where(Embedding.user_id == user_id))
        await session.commit()
