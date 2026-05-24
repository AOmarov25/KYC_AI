"""Phase 25 — chat / project sharing.

Three tables:

* ``chat_invites`` — polymorphic, scope = ``chat`` | ``project``.
  ``secret`` is unique and one-shot (``redeemed_at`` non-null
  blocks reuse). Optional ``expires_at`` (default 24 h, set by
  the application layer).
* ``chat_members`` — per-chat membership. The chat owner is the
  ``user_chats.user_id`` row, NOT a row here. Invited users
  appear here. ``invited_by_user_id`` tracks the inviter so we
  can enforce the per-spec eviction rule (inviter or owner can
  kick).
* ``project_members`` — symmetric for projects. Project members
  have access to every chat inside the project.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0026_sharing"
down_revision = "0025_isolated_chats"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "chat_invites",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("scope_type", sa.Text(), nullable=False),
        sa.Column(
            "scope_id", postgresql.UUID(as_uuid=True), nullable=False,
        ),
        sa.Column("secret", sa.String(48), nullable=False, unique=True),
        sa.Column(
            "created_by_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.Column(
            "expires_at", sa.DateTime(timezone=True), nullable=True,
        ),
        sa.Column(
            "redeemed_at", sa.DateTime(timezone=True), nullable=True,
        ),
        sa.Column(
            "redeemed_by_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.CheckConstraint(
            "scope_type IN ('chat','project')",
            name="ck_chat_invites_scope_type",
        ),
    )
    op.create_index(
        "idx_chat_invites_secret_open",
        "chat_invites",
        ["secret"],
        postgresql_where=sa.text("redeemed_at IS NULL"),
    )

    op.create_table(
        "chat_members",
        sa.Column(
            "chat_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("user_chats.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "invited_by_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "joined_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
    )

    op.create_table(
        "project_members",
        sa.Column(
            "project_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "invited_by_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "joined_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
    )


def downgrade() -> None:
    op.drop_table("project_members")
    op.drop_table("chat_members")
    op.drop_index("idx_chat_invites_secret_open", table_name="chat_invites")
    op.drop_table("chat_invites")
