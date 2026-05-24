"""referral rewards table

Revision ID: 0005_referral_rewards
Revises: 0004_referrals_init
Create Date: 2026-03-19
"""

from alembic import op
import sqlalchemy as sa

revision = "0005_referral_rewards"
down_revision = "0004_referrals_init"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "referral_rewards",
        sa.Column("id", sa.Uuid(), nullable=False, server_default=sa.text("gen_random_uuid()")),
        sa.Column(
            "referral_id",
            sa.Uuid(),
            sa.ForeignKey("referrals.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("reward_type", sa.String(length=32), nullable=False, server_default="pro_days"),
        sa.Column("reward_value", sa.Integer(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("idempotency_key", name="uq_referral_rewards_idempotency"),
    )


def downgrade():
    op.drop_table("referral_rewards")
