"""Phase 14 — research_sessions table.

Persists every ``/research`` session for admin-side visibility:
state machine state, plan as JSONB, timing, source counts, error
strings. The Telegram handler also caches the in-flight session in
Redis (per-user FSM with 24 h TTL), but the DB row is the durable
audit trail and lets us surface monthly quotas / aggregate stats.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0019_research_sessions"
down_revision = "0018_nextcloud_storage"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "research_sessions",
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
        sa.Column("tid", sa.BigInteger(), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column(
            "plan",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column(
            "state",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'started'"),
        ),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivery_format", sa.Text(), nullable=True),
        sa.Column("clarify_iterations", sa.Integer(), server_default="0"),
        sa.Column("sources_found", sa.Integer(), server_default="0"),
        sa.Column("sources_fetched", sa.Integer(), server_default="0"),
        sa.Column("total_tokens_in", sa.Integer(), server_default="0"),
        sa.Column("total_tokens_out", sa.Integer(), server_default="0"),
        sa.Column("success", sa.Boolean(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
    )
    op.create_index(
        "idx_research_sessions_tid_started",
        "research_sessions",
        ["tid", "started_at"],
        postgresql_using="btree",
        postgresql_ops={"started_at": "DESC"},
    )
    op.create_index(
        "idx_research_sessions_user_id",
        "research_sessions",
        ["user_id"],
    )


def downgrade() -> None:
    op.drop_index("idx_research_sessions_user_id", table_name="research_sessions")
    op.drop_index("idx_research_sessions_tid_started", table_name="research_sessions")
    op.drop_table("research_sessions")
