"""Phase 20 — isolated chats.

Adds ``user_chats.is_isolated``. When True, the agent loop:

* Skips ``extra_system`` injection (no profile / RAG / vault context).
* Skips ``/memory`` injection.
* Skips per-project and per-chat context prompts.
* Skips ``chat_recall`` and the rest of the stateful tools
  (``vault_*``, ``cloud_*``, ``micro_*``, ``build_file``,
  ``research_*``, ``chat_recall``) from the tool registry.
* Keeps only the bot's system prompt + a clear ISOLATED CHAT
  directive + the chat's own message history + neutral research
  tools (web_search, web_fetch, weather_fetch).

Unlike ``is_temporary``, isolated chats persist across switches —
they're not transient, just sterile. ``is_temporary`` and
``is_isolated`` are independent: a chat can be both, neither, or
either alone.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0025_isolated_chats"
down_revision = "0024_temp_chats"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "user_chats",
        sa.Column(
            "is_isolated",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )


def downgrade() -> None:
    op.drop_column("user_chats", "is_isolated")
