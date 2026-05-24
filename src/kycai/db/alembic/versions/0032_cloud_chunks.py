"""Phase I7 — cloud ingest chunks table.

V1 stores the raw chunked text of files pulled by the
``cloud_ingest_subscriptions`` worker.  Embedding generation + HNSW
+ BM25 integration with the existing ``note_chunks`` RAG pipeline is
deferred to a follow-up (V2 of the integrations track) because it
needs careful interleaving with the Phase 8B retrieval rankers — and
that has to wait until ``feat/cloud-integrations`` has merged back
into ``master`` so the rankers see one consistent schema.

The table is intentionally minimal so a future ALTER can add
embeddings / tsvector indexes in place rather than rebuild.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0032_cloud_chunks"
down_revision = "0031_cloud_integrations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "cloud_chunks",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "subscription_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "cloud_ingest_subscriptions.id", ondelete="CASCADE"
            ),
            nullable=False,
        ),
        sa.Column("user_tid", sa.BigInteger(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("resource_id", sa.Text(), nullable=False),
        sa.Column("resource_label", sa.Text(), nullable=True),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column(
            "content_tsv",
            postgresql.TSVECTOR(),
            nullable=True,
        ),
        sa.Column(
            "ingested_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.UniqueConstraint(
            "subscription_id",
            "resource_id",
            "chunk_index",
            name="uq_cloud_chunks_subscription_resource_chunk",
        ),
    )
    op.create_index(
        "ix_cloud_chunks_user",
        "cloud_chunks",
        ["user_tid"],
    )
    op.create_index(
        "ix_cloud_chunks_subscription",
        "cloud_chunks",
        ["subscription_id"],
    )
    # Basic full-text index — embedding + HNSW lands in the V2
    # follow-up that wires cloud_chunks into the note_chunks RRF
    # pipeline.
    op.execute(
        "CREATE INDEX ix_cloud_chunks_tsv "
        "ON cloud_chunks USING GIN (content_tsv);"
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION update_cloud_chunks_tsv()
        RETURNS trigger AS $$
        BEGIN
            NEW.content_tsv := to_tsvector('simple', NEW.content);
            RETURN NEW;
        END
        $$ LANGUAGE plpgsql;
        """
    )
    op.execute(
        "CREATE TRIGGER trg_cloud_chunks_tsv "
        "BEFORE INSERT OR UPDATE ON cloud_chunks "
        "FOR EACH ROW EXECUTE FUNCTION update_cloud_chunks_tsv();"
    )


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER IF EXISTS trg_cloud_chunks_tsv ON cloud_chunks;"
    )
    op.execute("DROP FUNCTION IF EXISTS update_cloud_chunks_tsv();")
    op.drop_index("ix_cloud_chunks_tsv", table_name="cloud_chunks")
    op.drop_index("ix_cloud_chunks_subscription", table_name="cloud_chunks")
    op.drop_index("ix_cloud_chunks_user", table_name="cloud_chunks")
    op.drop_table("cloud_chunks")
