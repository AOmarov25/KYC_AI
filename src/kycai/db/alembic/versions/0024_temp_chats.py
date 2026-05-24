"""Phase 19 — temporary chats.

Adds ``user_chats.is_temporary`` flag. A temp chat behaves like a
normal chat *while* the user is in it (turns persist to
chat_messages so the LLM has context within the chat), but the
moment the user switches away — to another chat, into a project,
out of a project, or via /chat new — the chat row and its
``chat_messages`` are HARD-deleted (cascade). Auto-naming and
switch-summary skip temp chats since both side-effects assume
durable storage.

Inside a temp chat the bot is also told (via system-prompt nudge)
not to push anything into ``/memory``, vault, or cloud unless the
user explicitly asks.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0024_temp_chats"
down_revision = "0023_context_prompts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "user_chats",
        sa.Column(
            "is_temporary",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )


def downgrade() -> None:
    op.drop_column("user_chats", "is_temporary")
