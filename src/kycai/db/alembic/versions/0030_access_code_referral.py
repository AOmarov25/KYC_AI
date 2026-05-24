"""access_codes: pending_referral_code carry-over from beta-bot

Revision ID: 0030_access_code_referral
Revises: 0029_onion_call_log
Create Date: 2026-04-29

Adds two nullable columns to ``access_codes`` so a referral code captured
in the beta-bot survives the access-code mint and lands on the row that
the user later redeems in the main bot.

Schema
------
  pending_referral_code         VARCHAR(32) NULL — original code text,
                                                   uppercased + stripped.
                                                   Matches the length of
                                                   ``user_referral_codes.referral_code``.
  pending_referral_applied_at   TIMESTAMPTZ NULL — set by ``activate_code``
                                                   the first time it
                                                   successfully wires up
                                                   a ``referrals`` row,
                                                   so retries / re-uses
                                                   of the same access-code
                                                   don't double-apply.

Both nullable: existing rows pre-migration are left alone, and codes that
arrive without a ref are simply ``NULL`` here. No index — neither column
is used in a hot lookup; we always reach the access-code by hash first
and then read these as side-data.
"""

from alembic import op
import sqlalchemy as sa

revision = "0030_access_code_referral"
down_revision = "0029_onion_call_log"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "access_codes",
        sa.Column("pending_referral_code", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "access_codes",
        sa.Column(
            "pending_referral_applied_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("access_codes", "pending_referral_applied_at")
    op.drop_column("access_codes", "pending_referral_code")
