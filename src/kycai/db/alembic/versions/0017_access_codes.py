"""access codes + trial tracking (closed-test onboarding)

Revision ID: 0017_access_codes
Revises: 0016_subagent_runs
Create Date: 2026-04-24

Introduces the closed-test activation flow: admins mint 25-char access
codes with ``/admin code create``; users redeem them by sending the
code as a plain message to the bot during onboarding, which grants a
3-day Enterprise trial. An APScheduler job reverts the plan to ``free``
when the trial expires and notifies the user via Telegram.

Tables:

* ``access_codes`` — minted codes, stored by SHA-256 hash (the
  plaintext is shown once in the admin reply and never persisted).
  ``status`` tracks lifecycle; ``current_uses``/``max_uses`` allow
  multi-use codes; ``expires_at`` lets admins time-box a code
  independently of the trial length.
* ``access_code_attempts`` — every redeem attempt (success or not) —
  feeds the 5-per-10-min rate limiter that blocks brute-forcing.

Column on ``users``:

* ``trial_expires_at`` — NULL for never-activated + paid-enterprise
  users; a timestamp for trial users. The revert job only touches
  rows where this column is non-null, so it cannot downgrade a real
  paying customer.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0017_access_codes"
down_revision = "0016_subagent_runs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "access_codes",
        sa.Column(
            "id",
            sa.dialects.postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("code_hash", sa.LargeBinary(length=32), nullable=False),
        sa.Column(
            "status",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'active'"),
        ),
        sa.Column("max_uses", sa.Integer, nullable=False, server_default=sa.text("1")),
        sa.Column(
            "current_uses", sa.Integer, nullable=False, server_default=sa.text("0")
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("created_by_tid", sa.BigInteger, nullable=True),
        sa.UniqueConstraint("code_hash", name="uq_access_codes_code_hash"),
    )
    op.create_index(
        "ix_access_codes_status_created",
        "access_codes",
        ["status", "created_at"],
    )

    op.create_table(
        "access_code_attempts",
        sa.Column(
            "id",
            sa.dialects.postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("telegram_id", sa.BigInteger, nullable=False),
        sa.Column("success", sa.Boolean, nullable=False),
        sa.Column("reason", sa.String(length=32), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index(
        "ix_access_code_attempts_tid_created",
        "access_code_attempts",
        ["telegram_id", "created_at"],
    )

    op.add_column(
        "users",
        sa.Column("trial_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_users_trial_expires_at",
        "users",
        ["trial_expires_at"],
        postgresql_where=sa.text("trial_expires_at IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_users_trial_expires_at", table_name="users")
    op.drop_column("users", "trial_expires_at")
    op.drop_index(
        "ix_access_code_attempts_tid_created", table_name="access_code_attempts"
    )
    op.drop_table("access_code_attempts")
    op.drop_index("ix_access_codes_status_created", table_name="access_codes")
    op.drop_table("access_codes")
