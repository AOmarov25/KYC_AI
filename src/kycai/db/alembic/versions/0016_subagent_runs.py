"""subagent_runs table (Phase C.0 sub-agent framework)

Revision ID: 0016_subagent_runs
Revises: 0015_cloud_budget_and_log
Create Date: 2026-04-24

One row per sub-agent execution (Phase C.0 ships ``planner``). Captures
outcome, token spend, latency, and — optionally — the parent turn that
spawned the run, so we can later answer: "how often does spawning a
planner actually help?" The table is additive, kycai-owned, and has
no foreign keys pointing into it; downgrade is a straight drop.

Writes are best-effort from ``kycai.agents.subagent.run_subagent``
when the caller hands in a session_factory; sub-agent runs without a
session_factory still land in Prometheus + structlog.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0016_subagent_runs"
down_revision = "0015_cloud_budget_and_log"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "subagent_runs",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            nullable=False,
        ),
        sa.Column(
            "parent_turn_id",
            postgresql.UUID(as_uuid=True),
            nullable=True,
        ),
        sa.Column("subagent_type", sa.String(50), nullable=False),
        sa.Column("task_preview", sa.Text(), nullable=True),
        sa.Column(
            "success",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "iterations_used",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
        sa.Column(
            "tokens_in",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
        sa.Column(
            "tokens_out",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
        sa.Column(
            "latency_ms",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "idx_subagent_runs_type_created",
        "subagent_runs",
        ["subagent_type", sa.text("created_at DESC")],
    )
    op.create_index(
        "idx_subagent_runs_parent_turn",
        "subagent_runs",
        ["parent_turn_id"],
    )


def downgrade() -> None:
    op.drop_index("idx_subagent_runs_parent_turn", table_name="subagent_runs")
    op.drop_index("idx_subagent_runs_type_created", table_name="subagent_runs")
    op.drop_table("subagent_runs")
