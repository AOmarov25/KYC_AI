"""cloud budget + call log tables (Phase B.3 OpenRouter)

Revision ID: 0015_cloud_budget_and_log
Revises: 0014_user_plan_add_tiers
Create Date: 2026-04-24

Adds the two tables needed to track OpenRouter (cloud-tier) usage:

- ``user_cloud_budget`` — per-user daily/monthly USD caps and the
  running totals. Populated lazily on a user's first cloud call.
- ``cloud_call_log`` — append-only log of every cloud inference
  turn: which model, cost, tokens, latency, surface. Drives both
  Prometheus observability and finance reporting.

Both tables live in the kycai-owned schema, not LiteLLM's. The
Phase B.1 incident's prisma-wipe class of risk does not apply:
Alembic owns these tables, LiteLLM's schema.prisma doesn't know
they exist, and ``DISABLE_SCHEMA_UPDATE=True`` keeps LiteLLM from
attempting to "fix" the drift. See ``logs/phase-b1-incident.md``
for context.

Downgrade drops both tables. Safe because the data is additive —
no foreign keys point into these tables from anything else.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0015_cloud_budget_and_log"
down_revision = "0014_user_plan_add_tiers"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "user_cloud_budget",
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
            nullable=False,
        ),
        sa.Column(
            "daily_cap_usd",
            sa.Numeric(6, 4),
            nullable=False,
            server_default="0.00",
        ),
        sa.Column(
            "monthly_cap_usd",
            sa.Numeric(8, 4),
            nullable=False,
            server_default="0.00",
        ),
        sa.Column(
            "used_today_usd",
            sa.Numeric(8, 4),
            nullable=False,
            server_default="0",
        ),
        sa.Column(
            "used_month_usd",
            sa.Numeric(8, 4),
            nullable=False,
            server_default="0",
        ),
        sa.Column(
            "reset_day",
            sa.Date(),
            nullable=False,
            server_default=sa.text("CURRENT_DATE"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )

    op.create_table(
        "cloud_call_log",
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
            nullable=True,
        ),
        sa.Column("turn_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("model_alias", sa.String(50), nullable=False),
        sa.Column("or_model_id", sa.String(120), nullable=True),
        sa.Column("or_gen_id", sa.String(120), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("cost_usd", sa.Numeric(10, 8), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("api_surface", sa.String(20), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "idx_cloud_log_user_created",
        "cloud_call_log",
        ["user_id", sa.text("created_at DESC")],
    )
    op.create_index(
        "idx_cloud_log_gen_id",
        "cloud_call_log",
        ["or_gen_id"],
    )
    op.create_index(
        "idx_cloud_log_created",
        "cloud_call_log",
        [sa.text("created_at DESC")],
    )


def downgrade() -> None:
    op.drop_index("idx_cloud_log_created", table_name="cloud_call_log")
    op.drop_index("idx_cloud_log_gen_id", table_name="cloud_call_log")
    op.drop_index("idx_cloud_log_user_created", table_name="cloud_call_log")
    op.drop_table("cloud_call_log")
    op.drop_table("user_cloud_budget")
