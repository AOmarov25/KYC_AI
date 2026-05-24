"""onion_call_log audit table for /onionKyc pipeline (Phase 27 C5)

Revision ID: 0029_onion_call_log
Revises: 0028_user_notes_immutable
Create Date: 2026-04-27

Per-call audit trail for the /onionKyc darknet OSINT pipeline. Every
search / dive / map invocation lands one row here, regardless of
success or failure. The admin daily summary (registered in
``kycai.jobs.onion_audit_summary``) aggregates the previous 24h
worth of rows and posts a Telegram summary to the admin chat.

Why a dedicated table (not cloud_call_log)?
-------------------------------------------

  • Different schema — query string, target URL, hit count, content
    blocks fired — none of which fit cloud_call_log's token-cost
    columns.
  • Different retention — Tor-related ops carry forensic / compliance
    weight that justifies preserving them longer than the rolling
    cloud_call_log window.
  • Different privacy posture — query and URL are user-supplied free
    text, so the admin summary deliberately truncates them; the raw
    table preserves the full string for incident investigation.

Schema
------
  id              UUID PK
  user_id         UUID FK → users.id  (CASCADE on delete)
  telegram_id     BIGINT — keeps the audit row useful even if the
                  user record is later purged
  action          VARCHAR(16)  ← 'search' | 'dive' | 'map'
  query           TEXT NULL    ← /onionKyc <query>
  url             TEXT NULL    ← /onionKyc_dive|map <url>
  is_onion_url    BOOL DEFAULT false
  hit_count       INT NULL     ← search: number of results
  pages_crawled   INT NULL     ← map: pages walked
  duration_s      NUMERIC(8,2) NULL
  blocked_categories TEXT[]    ← content_filter.redact() outcome
  status          VARCHAR(16)  ← 'success' | 'blocked' | 'error' | 'timeout'
  error           TEXT NULL    ← stringified exception class name
  created_at      TIMESTAMPTZ  ← server_default NOW()

Indexes
-------
  ix_onion_call_log_user_created  (user_id, created_at DESC)
  ix_onion_call_log_created       (created_at DESC) — used by the
                                   admin daily-summary aggregator
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "0029_onion_call_log"
down_revision = "0028_user_notes_immutable"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "onion_call_log",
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
        sa.Column("telegram_id", sa.BigInteger(), nullable=True),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("query", sa.Text(), nullable=True),
        sa.Column("url", sa.Text(), nullable=True),
        sa.Column(
            "is_onion_url",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column("hit_count", sa.Integer(), nullable=True),
        sa.Column("pages_crawled", sa.Integer(), nullable=True),
        sa.Column("duration_s", sa.Numeric(8, 2), nullable=True),
        sa.Column(
            "blocked_categories",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
    )
    op.create_index(
        "ix_onion_call_log_user_created",
        "onion_call_log",
        ["user_id", sa.text("created_at DESC")],
    )
    op.create_index(
        "ix_onion_call_log_created",
        "onion_call_log",
        [sa.text("created_at DESC")],
    )


def downgrade() -> None:
    op.drop_index("ix_onion_call_log_created", table_name="onion_call_log")
    op.drop_index(
        "ix_onion_call_log_user_created", table_name="onion_call_log"
    )
    op.drop_table("onion_call_log")
