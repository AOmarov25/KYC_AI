"""extend user_plan enum with zeroclaw + enterprise

Revision ID: 0014_user_plan_add_tiers
Revises: 0013_subscription_events
Create Date: 2026-04-23

Adds the two higher tiers that were deferred in migration 0013 until
they were actually needed. The `PLANS` catalog in
``src/kycai/config/plans.py`` already describes ``zeroclaw`` and
``enterprise`` with appropriate quotas (unlimited for ``enterprise``);
this migration opens the Postgres enum so operators can set the plan
column to those values.

Downgrade is a no-op in Postgres — enum values cannot be removed
without rewriting every row that references the enum, which is more
invasive than the addition itself. If a rollback is truly required,
demote any rows first (UPDATE users SET plan='pro' WHERE plan IN
('zeroclaw','enterprise')) then manually recreate the enum.
"""
from alembic import op

revision = "0014_user_plan_add_tiers"
down_revision = "0013_subscription_events"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Must commit outside a transaction — ALTER TYPE ADD VALUE cannot
    # run inside a transaction block on older PG; IF NOT EXISTS makes
    # this idempotent on re-runs.
    op.execute("COMMIT")
    op.execute("ALTER TYPE user_plan ADD VALUE IF NOT EXISTS 'zeroclaw'")
    op.execute("ALTER TYPE user_plan ADD VALUE IF NOT EXISTS 'enterprise'")


def downgrade() -> None:
    # Intentional no-op. See module docstring.
    pass
