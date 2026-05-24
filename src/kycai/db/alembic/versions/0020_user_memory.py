"""Phase 15 — user-editable memory column on ``user_profiles``.

Single nullable text column. Hard size cap (4000 chars ≈ 1000
tokens) is enforced at the application layer in
:mod:`kycai.profile.memory`; no DB-side check constraint so a
future cap bump doesn't need a migration.

This is *not* the vault — vault is a structured per-note system
with tags, folders, RAG, revisions. ``user_memory`` is a single
free-form blob that the user can edit via ``/memory`` and that the
bot appends to the system prompt below the bot's own rules so the
LLM treats it as user preferences, not bot policy.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0020_user_memory"
down_revision = "0019_research_sessions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "user_profiles",
        sa.Column("user_memory", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("user_profiles", "user_memory")
