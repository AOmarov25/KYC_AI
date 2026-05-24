"""user_notes table + pgvector extension (Phase 8A)

Revision ID: 0007_user_notes
Revises: 0006_users_litellm_keys
Create Date: 2026-04-21

Creates the `user_notes` table backing the Obsidian-style personal vault
(ТЗ §5). Also enables the `pgvector` extension so Phase 8B can add chunk
embeddings without another migration.

Schema highlights
-----------------
* id              UUID primary key (gen_random_uuid()).
* user_id         UUID, references users.id (FK declared here for strict
                  isolation; repository layer still filters by user_id).
* slug            per-user unique filename stem (partial unique index skips
                  soft-deleted rows so a new note can reuse a deleted slug).
* tags            JSONB array of strings; GIN index for tag queries.
* revision        int for optimistic locking (Phase 8C will surface diff UI
                  on conflict; Phase 8A returns 409 equivalent).
* size_bytes      cached file size for tier-limit enforcement without stat().
* deleted_at      soft-delete column; background cleanup handled later.

Reversible. pgvector extension is NOT dropped on downgrade because other
tables may start using it once Phase 8B lands.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0007_user_notes"
down_revision = "0006_users_litellm_keys"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("CREATE EXTENSION IF NOT EXISTS vector;")

    op.create_table(
        "user_notes",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("slug", sa.String(160), nullable=False),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column(
            "tags",
            postgresql.JSONB,
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("path", sa.Text, nullable=False),
        sa.Column(
            "revision",
            sa.Integer,
            nullable=False,
            server_default=sa.text("1"),
        ),
        sa.Column(
            "size_bytes",
            sa.Integer,
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    )

    # Partial unique: slug unique per user, ignoring soft-deleted rows.
    op.create_index(
        "ix_user_notes_user_slug_active",
        "user_notes",
        ["user_id", "slug"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )

    # List ordering (recent first) — partial to match common query shape.
    op.create_index(
        "ix_user_notes_user_updated",
        "user_notes",
        ["user_id", sa.text("updated_at DESC")],
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "ix_user_notes_user_created",
        "user_notes",
        ["user_id", sa.text("created_at DESC")],
        postgresql_where=sa.text("deleted_at IS NULL"),
    )

    # Tag containment queries.
    op.create_index(
        "ix_user_notes_tags_gin",
        "user_notes",
        ["tags"],
        postgresql_using="gin",
    )

    # Retention sweeper index.
    op.create_index(
        "ix_user_notes_deleted_at",
        "user_notes",
        ["deleted_at"],
        postgresql_where=sa.text("deleted_at IS NOT NULL"),
    )


def downgrade():
    op.drop_index("ix_user_notes_deleted_at", table_name="user_notes")
    op.drop_index("ix_user_notes_tags_gin", table_name="user_notes")
    op.drop_index("ix_user_notes_user_created", table_name="user_notes")
    op.drop_index("ix_user_notes_user_updated", table_name="user_notes")
    op.drop_index("ix_user_notes_user_slug_active", table_name="user_notes")
    op.drop_table("user_notes")
    # NOTE: pgvector extension intentionally preserved for Phase 8B.
