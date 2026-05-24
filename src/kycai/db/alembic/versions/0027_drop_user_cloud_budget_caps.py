"""Phase E.7 — drop vestigial user_cloud_budget cap columns.

The ``daily_cap_usd`` and ``monthly_cap_usd`` columns on
``user_cloud_budget`` are vestigial: the cloud-routing budget gate
reads caps from ``kycai.config.plans.TIER_CLOUD_MATRIX`` (per-plan
config) and never reads these DB columns. The post-call cost tracker
in ``cloud_cost.record_cloud_call`` only writes ``used_today_usd``,
``used_month_usd``, and ``reset_day``. Per the budget audit at
``/tmp/budget-cap-audit.md`` (2026-04-26), these columns are
load-bearing for nothing — they just mirror plan caps that the gate
already authoritatively reads from configuration.

Drop them to remove the source of confusion (operator briefly
believed the DB column was authoritative, leading to misdiagnosis
of the "$1 cap not enforced" finding).

This is a DDL-only migration with no data loss: the columns
contain values the gate never read.

Downgrade restores the columns with the same defaults the original
migration 0015 specified, but without the historical values
(re-derive from plan caps via a one-shot UPDATE if needed).
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0027_drop_user_cloud_budget_caps"
down_revision = "0026_sharing"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_column("user_cloud_budget", "daily_cap_usd")
    op.drop_column("user_cloud_budget", "monthly_cap_usd")


def downgrade() -> None:
    op.add_column(
        "user_cloud_budget",
        sa.Column(
            "daily_cap_usd",
            sa.Numeric(6, 4),
            nullable=False,
            server_default=sa.text("0.00"),
        ),
    )
    op.add_column(
        "user_cloud_budget",
        sa.Column(
            "monthly_cap_usd",
            sa.Numeric(8, 4),
            nullable=False,
            server_default=sa.text("0.00"),
        ),
    )
