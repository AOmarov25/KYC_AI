"""users.litellm_virtual_key_id + team_id (Phase 5.1 Gate 1)

Revision ID: 0006_users_litellm_keys
Revises: 0005_referral_rewards
Create Date: 2026-04-20

Adds two nullable columns to the `users` table:
  - litellm_virtual_key_id : opaque id returned by LiteLLM /key/generate,
    stored encrypted via kycai.crypto.tokens (single Fernet key from
    TOKEN_ENCRYPTION_KEY). Unique when set.
  - litellm_team_id        : team handle the key is bound to (e.g. "default").

Both nullable so the migration is zero-downtime and existing users keep
working on master-key fallback until Gate 1 provisioning fills them in.

Reversible — downgrade drops the columns and the unique constraint.
"""

from alembic import op
import sqlalchemy as sa

revision = "0006_users_litellm_keys"
down_revision = "0005_referral_rewards"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "users",
        sa.Column("litellm_virtual_key_id", sa.Text(), nullable=True),
    )
    op.add_column(
        "users",
        sa.Column("litellm_team_id", sa.Text(), nullable=True),
    )
    op.create_unique_constraint(
        "uq_users_litellm_virtual_key_id",
        "users",
        ["litellm_virtual_key_id"],
    )


def downgrade():
    op.drop_constraint("uq_users_litellm_virtual_key_id", "users", type_="unique")
    op.drop_column("users", "litellm_team_id")
    op.drop_column("users", "litellm_virtual_key_id")
