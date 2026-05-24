"""referrals domain tables

Revision ID: 0004_referrals_init
Revises: 0003_billing_tx_from_address
Create Date: 2026-03-19
"""

from alembic import op
import sqlalchemy as sa

revision = "0004_referrals_init"
down_revision = "0003_billing_tx_from_address"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "user_referral_codes",
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("referral_code", sa.String(length=32), nullable=False, unique=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
    )

    op.create_table(
        "referrals",
        sa.Column("id", sa.Uuid(), nullable=False, server_default=sa.text("gen_random_uuid()")),
        sa.Column(
            "referrer_user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "referee_user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("referral_code", sa.String(length=32), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "pending",
                "qualified",
                "rejected",
                "blocked",
                name="referral_status",
            ),
            nullable=False,
            server_default="pending",
        ),
        sa.Column("qualified_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("referee_user_id", name="uq_referrals_referee_user_id"),
    )
    op.create_index("ix_referrals_referrer_status", "referrals", ["referrer_user_id", "status"])


def downgrade():
    op.drop_index("ix_referrals_referrer_status", table_name="referrals")
    op.drop_table("referrals")
    op.drop_table("user_referral_codes")
    op.execute("DROP TYPE referral_status")
