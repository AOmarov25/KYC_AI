"""billing transaction sender address + stronger idempotency

Revision ID: 0003_billing_tx_from_address
Revises: 0002_expand_auth_audit_usage_billing
Create Date: 2026-03-18
"""

from alembic import op
import sqlalchemy as sa

revision = "0003_billing_tx_from_address"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "billing_transactions",
        sa.Column("from_address", sa.String(length=128), nullable=False, server_default=""),
    )
    op.drop_constraint("uq_billing_provider_tx", "billing_transactions", type_="unique")
    op.create_unique_constraint(
        "uq_billing_provider_tx_from",
        "billing_transactions",
        ["provider", "provider_tx_id", "from_address"],
    )


def downgrade():
    op.drop_constraint("uq_billing_provider_tx_from", "billing_transactions", type_="unique")
    op.create_unique_constraint(
        "uq_billing_provider_tx", "billing_transactions", ["provider", "provider_tx_id"]
    )
    op.drop_column("billing_transactions", "from_address")
