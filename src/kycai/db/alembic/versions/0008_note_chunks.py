"""note_chunks table for hybrid RAG (Phase 8B)

Revision ID: 0008_note_chunks
Revises: 0007_user_notes
Create Date: 2026-04-21

Builds the RAG storage layer on top of Phase 8A's user_notes. Each chunk
carries a 1024-dim embedding (Qwen3-Embedding-0.6B via kus-embed) and a
tsvector for BM25-style lexical search, so the hybrid searcher can fuse
the two rankings with RRF.

Design notes
------------
* ``is_tombstoned`` columns marks superseded-but-not-yet-reaped rows. We
  tombstone instead of deleting so concurrent searches that started
  against revision N-1 still find their chunks until they finish.
* Partial indexes (``WHERE is_tombstoned = FALSE``) keep the hot set
  small: the HNSW build cost and search latency both scale with row
  count, so the partial predicate is load-bearing.
* ``content_tsv`` is populated by trigger, not application code, so
  callers cannot accidentally skip the indexing step.
* ``to_tsvector('simple', ...)`` is deliberate — Postgres's stemmers are
  English-only by default and the vault is bilingual (Russian + English).
  'simple' keeps words as-is, which is what we want for RRF fusion with
  pgvector; stemming would bias the lexical score against Russian terms.

Reversible.
"""

from alembic import op

revision = "0008_note_chunks"
down_revision = "0007_user_notes"
branch_labels = None
depends_on = None


def upgrade():
    # Table: FK to user_notes so a hard-delete cascades; denormalised
    # ``user_id`` lets search queries filter without a join to user_notes
    # when the note id is not known.
    op.execute(
        """
        CREATE TABLE note_chunks (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            note_id UUID NOT NULL REFERENCES user_notes(id) ON DELETE CASCADE,
            user_id UUID NOT NULL,
            chunk_index INTEGER NOT NULL,
            revision INTEGER NOT NULL,
            content TEXT NOT NULL,
            heading_path JSONB NOT NULL DEFAULT '[]'::jsonb,
            token_count INTEGER NOT NULL,
            embedding vector(1024),
            content_tsv tsvector,
            is_tombstoned BOOLEAN NOT NULL DEFAULT FALSE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            tombstoned_at TIMESTAMPTZ,
            CONSTRAINT uq_note_chunks_revision
                UNIQUE (note_id, revision, chunk_index)
        );
        """
    )

    # Hot user-isolation scan. Partial so tombstones don't weigh it down.
    op.execute(
        """
        CREATE INDEX ix_note_chunks_user_active
        ON note_chunks (user_id)
        WHERE is_tombstoned = FALSE;
        """
    )

    # HNSW ANN over cosine distance. m=16/ef_construction=64 matches
    # pgvector defaults; we can tune later without a migration.
    op.execute(
        """
        CREATE INDEX ix_note_chunks_embedding_hnsw
        ON note_chunks USING hnsw (embedding vector_cosine_ops)
        WITH (m = 16, ef_construction = 64)
        WHERE is_tombstoned = FALSE;
        """
    )

    # GIN over tsvector for lexical BM25 (ts_rank_cd).
    op.execute(
        """
        CREATE INDEX ix_note_chunks_content_tsv
        ON note_chunks USING GIN (content_tsv)
        WHERE is_tombstoned = FALSE;
        """
    )

    # Fast cascade-delete path.
    op.execute(
        """
        CREATE INDEX ix_note_chunks_note_id
        ON note_chunks (note_id);
        """
    )

    # Trigger keeps content_tsv in sync with content. Using 'simple' so
    # Russian tokens aren't stemmed away — see module docstring.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION update_note_chunks_tsv() RETURNS trigger AS $$
        BEGIN
            NEW.content_tsv := to_tsvector('simple', COALESCE(NEW.content, ''));
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql;
        """
    )

    op.execute(
        """
        CREATE TRIGGER trg_note_chunks_tsv_update
        BEFORE INSERT OR UPDATE OF content ON note_chunks
        FOR EACH ROW EXECUTE FUNCTION update_note_chunks_tsv();
        """
    )


def downgrade():
    op.execute("DROP TRIGGER IF EXISTS trg_note_chunks_tsv_update ON note_chunks;")
    op.execute("DROP FUNCTION IF EXISTS update_note_chunks_tsv();")
    op.execute("DROP INDEX IF EXISTS ix_note_chunks_note_id;")
    op.execute("DROP INDEX IF EXISTS ix_note_chunks_content_tsv;")
    op.execute("DROP INDEX IF EXISTS ix_note_chunks_embedding_hnsw;")
    op.execute("DROP INDEX IF EXISTS ix_note_chunks_user_active;")
    op.execute("DROP TABLE IF EXISTS note_chunks;")
