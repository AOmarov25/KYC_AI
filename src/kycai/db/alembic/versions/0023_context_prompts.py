"""Phase 18 — context prompts on projects and chats.

Two nullable text columns; both are user-editable hints injected
into the system prompt below the bot's own rules and above the
``/memory`` USER PREFERENCES block. Hierarchy at runtime:

  1. Bot system prompt (highest)
  2. Caller-supplied extra_system (profile + RAG + vault)
  3. PROJECT CONTEXT (if user is inside a project)
  4. CHAT CONTEXT (if active chat has one)
  5. USER PREFERENCES (/memory) (lowest)

Cap is enforced in the application layer
(``CONTEXT_PROMPT_MAX_CHARS = 4000``) so future bumps don't need
a migration.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0023_context_prompts"
down_revision = "0022_projects"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "projects",
        sa.Column("context_prompt", sa.Text(), nullable=True),
    )
    op.add_column(
        "user_chats",
        sa.Column("context_prompt", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("user_chats", "context_prompt")
    op.drop_column("projects", "context_prompt")
