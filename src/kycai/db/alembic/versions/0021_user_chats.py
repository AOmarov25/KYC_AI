"""Phase 16 — multiple chats per user.

Three changes:

* ``user_chats`` — one row per logical chat. Title may be NULL until
  the auto-namer fires after 2-3 messages. ``summary`` carries a
  short blurb generated when the user *switches away from* this
  chat — it's the digest the new chat shows the user, and it's also
  what the cross-chat recall tool reads first when ranking
  neighbour chats.
* ``chat_messages`` — every user/assistant turn ever exchanged on a
  given chat (capped at 1000 per chat by application-side trim, not
  a DB constraint, so the cap can be bumped without a migration).
  Has an index on ``(chat_id, created_at)`` for ordered retrieval
  and a Postgres FTS GIN index on ``content`` so the recall tool
  can run substring / full-text queries cheaply.
* ``user_profiles.active_chat_id`` — pointer to the current
  conversation. The Telegram handler resolves this on every turn;
  ``/chat <n>`` flips it.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0021_user_chats"
down_revision = "0020_user_memory"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "user_chats",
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
            nullable=False,
        ),
        sa.Column("title", sa.Text(), nullable=True),
        sa.Column("summary", sa.Text(), nullable=True),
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
        sa.Column(
            "last_used_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.Column(
            "message_count", sa.Integer(), nullable=False, server_default="0",
        ),
        sa.Column(
            "deleted_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
    )
    op.create_index(
        "idx_user_chats_user_recent",
        "user_chats",
        ["user_id", "last_used_at"],
        postgresql_using="btree",
        postgresql_ops={"last_used_at": "DESC"},
        postgresql_where=sa.text("deleted_at IS NULL"),
    )

    op.create_table(
        "chat_messages",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "chat_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("user_chats.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
    )
    op.create_index(
        "idx_chat_messages_chat_created",
        "chat_messages",
        ["chat_id", "created_at"],
    )
    # FTS GIN index — Postgres ``simple`` config so we get hits on
    # mixed Russian/English without per-language stop-word logic.
    # The recall query uses ``websearch_to_tsquery`` for natural
    # phrasing.
    op.execute(
        "CREATE INDEX idx_chat_messages_fts ON chat_messages "
        "USING gin (to_tsvector('simple', content))"
    )

    op.add_column(
        "user_profiles",
        sa.Column(
            "active_chat_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("user_chats.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("user_profiles", "active_chat_id")
    op.execute("DROP INDEX IF EXISTS idx_chat_messages_fts")
    op.drop_index(
        "idx_chat_messages_chat_created", table_name="chat_messages",
    )
    op.drop_table("chat_messages")
    op.drop_index(
        "idx_user_chats_user_recent", table_name="user_chats",
    )
    op.drop_table("user_chats")
