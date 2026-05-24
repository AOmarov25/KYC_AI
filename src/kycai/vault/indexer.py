"""Async indexer for vault notes — Phase 8B.

Chunks a note body, embeds each chunk via ``kus-embed`` (or the direct
upstream), and stores the result in ``note_chunks`` with a tombstone-
then-insert strategy so readers don't see partial state.

Strict ordering rules
---------------------
1. Chunk with :func:`kycai.vault.chunker.chunk_markdown` (pure, fast).
2. Call the embedding endpoint in a single batch to keep latency low —
   a Qwen3-Embedding-0.6B call handles many inputs at once, and the
   dimensionality check below guards against silent model swaps.
3. Tombstone the previous revision's chunks BEFORE inserting new ones
   (``exclude_revision=note.revision`` in case this is a re-run with
   the same revision). This prevents search from seeing mixed revisions.
4. Insert new rows in the same transaction, then commit.

Retry / failure handling
------------------------
Transient embedding failures retry with exponential backoff. If every
attempt fails, :class:`EmbeddingServiceError` propagates and the caller
(repository) decides whether to swallow or surface. Partial embedding
batches are rejected outright — a 1024-dim mismatch likely means the
upstream model was swapped, and silently indexing shorter vectors would
poison ANN recall.

Delete/soft-delete helpers are exposed so the repository layer can keep
chunks in sync with the note lifecycle in one consistent place.
"""

from __future__ import annotations

import asyncio
import logging
import os
import uuid
from datetime import datetime, timezone

import httpx
from sqlalchemy import delete, update
from sqlalchemy.ext.asyncio import AsyncSession

from kycai.db.models import NoteChunk, UserNote
from kycai.vault.chunker import Chunk, chunk_markdown

logger = logging.getLogger(__name__)


class IndexerError(Exception):
    """Base class for indexer failures."""


class EmbeddingServiceError(IndexerError):
    """Embedding endpoint unreachable, timed out, or returned wrong shape."""


EMBEDDING_URL = os.environ.get(
    "EMBEDDING_ENDPOINT_URL",
    "http://10.200.0.2:8084/v1/embeddings",
)
EMBEDDING_MODEL = os.environ.get("EMBEDDING_MODEL_NAME", "embedding")
EMBEDDING_TIMEOUT = float(os.environ.get("EMBEDDING_TIMEOUT_SECONDS", "30.0"))
EMBEDDING_DIM = 1024
MAX_RETRIES = 3
BASE_BACKOFF = 2.0


async def _embed_batch(texts: list[str]) -> list[list[float]]:
    """Call the embedding endpoint for *texts*, retrying on transient failures.

    Raises :class:`EmbeddingServiceError` if the endpoint returns the wrong
    shape or every attempt fails.
    """
    if not texts:
        return []

    last_exc: Exception | None = None
    async with httpx.AsyncClient(timeout=EMBEDDING_TIMEOUT) as client:
        for attempt in range(MAX_RETRIES):
            try:
                resp = await client.post(
                    EMBEDDING_URL,
                    json={
                        "model": EMBEDDING_MODEL,
                        "input": texts,
                        "encoding_format": "float",
                    },
                )
                resp.raise_for_status()
                data = resp.json()
                embeddings = [item["embedding"] for item in data["data"]]
                if len(embeddings) != len(texts):
                    raise EmbeddingServiceError(
                        f"Expected {len(texts)} embeddings, got {len(embeddings)}"
                    )
                for i, vec in enumerate(embeddings):
                    if len(vec) != EMBEDDING_DIM:
                        raise EmbeddingServiceError(
                            f"Expected {EMBEDDING_DIM}-dim, got {len(vec)} at index {i}"
                        )
                return embeddings
            except (httpx.HTTPError, KeyError, EmbeddingServiceError) as e:
                last_exc = e
                backoff = BASE_BACKOFF * (2**attempt)
                logger.warning(
                    "Embed attempt %d/%d failed: %s — retrying in %.1fs",
                    attempt + 1,
                    MAX_RETRIES,
                    e,
                    backoff,
                )
                if attempt < MAX_RETRIES - 1:
                    await asyncio.sleep(backoff)

    raise EmbeddingServiceError(
        f"Embedding failed after {MAX_RETRIES} attempts: {last_exc}"
    )


async def _tombstone_old_chunks(
    session: AsyncSession,
    note_id: uuid.UUID,
    exclude_revision: int | None,
) -> int:
    """Mark existing live chunks for *note_id* as tombstoned.

    If ``exclude_revision`` is not None, chunks matching that revision are
    kept live (lets idempotent re-indexing at the same revision be a no-op
    on the tombstone side). Passing ``None`` tombstones everything — used
    on soft-delete.
    """
    now = datetime.now(timezone.utc)
    stmt = (
        update(NoteChunk)
        .where(
            NoteChunk.note_id == note_id,
            NoteChunk.is_tombstoned.is_(False),
        )
        .values(is_tombstoned=True, tombstoned_at=now)
    )
    if exclude_revision is not None:
        stmt = stmt.where(NoteChunk.revision != exclude_revision)

    result = await session.execute(stmt)
    return result.rowcount or 0


async def tombstone_chunks_by_note(
    session: AsyncSession,
    note_id: uuid.UUID,
) -> int:
    """Tombstone every live chunk for *note_id*. Commits immediately.

    Thin public wrapper over :func:`_tombstone_old_chunks` used by the
    repository on soft-delete. Hard-delete callers should use
    :func:`delete_chunks_by_note` instead.
    """
    count = await _tombstone_old_chunks(session, note_id, exclude_revision=None)
    await session.commit()
    return count


async def delete_chunks_by_note(
    session: AsyncSession,
    note_id: uuid.UUID,
) -> int:
    """Hard-delete every chunk for a note. Used by hard-delete path.

    Normally FK ON DELETE CASCADE handles this when user_notes.id is
    deleted, but some call sites hard-delete the chunks while keeping the
    note row (e.g. re-index from scratch).
    """
    stmt = delete(NoteChunk).where(NoteChunk.note_id == note_id)
    result = await session.execute(stmt)
    await session.commit()
    return result.rowcount or 0


async def index_note(
    session: AsyncSession,
    note: UserNote,
    body: str,
) -> int:
    """Chunk, embed, and upsert chunks for *note*.

    Tombstones prior-revision chunks before inserting new ones. Commits
    on success; on embedding failure, raises — the caller chooses whether
    to rollback or let the transaction's existing state stand.

    Returns the number of chunks inserted (may be 0 for an empty body).
    """
    chunks: list[Chunk] = chunk_markdown(body)
    if not chunks:
        logger.info("Note %s has no chunks (empty body)", note.id)
        await _tombstone_old_chunks(session, note.id, exclude_revision=None)
        await session.commit()
        return 0

    embeddings = await _embed_batch([c.content for c in chunks])

    await _tombstone_old_chunks(
        session, note.id, exclude_revision=note.revision
    )

    now = datetime.now(timezone.utc)
    for chunk, emb in zip(chunks, embeddings, strict=True):
        row = NoteChunk(
            note_id=note.id,
            user_id=note.user_id,
            chunk_index=chunk.chunk_index,
            revision=note.revision,
            content=chunk.content,
            heading_path=chunk.heading_path,
            token_count=chunk.token_count,
            embedding=emb,
            is_tombstoned=False,
            created_at=now,
        )
        session.add(row)

    await session.commit()
    logger.info(
        "Indexed %d chunks for note %s rev %d",
        len(chunks),
        note.id,
        note.revision,
    )
    return len(chunks)


__all__ = [
    "EMBEDDING_DIM",
    "EmbeddingServiceError",
    "IndexerError",
    "delete_chunks_by_note",
    "index_note",
    "tombstone_chunks_by_note",
]
