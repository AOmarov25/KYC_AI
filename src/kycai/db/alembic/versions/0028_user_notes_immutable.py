"""user_notes.is_immutable for Karpathy-style raw layer (Phase 26A)

Revision ID: 0028_user_notes_immutable
Revises: 0027_drop_user_cloud_budget_caps
Create Date: 2026-04-27

Adds an ``is_immutable BOOL`` column on ``user_notes``. When set true
the repository's update_note / append_note / delete_note / move_note
guards refuse to mutate the row, returning a structured error the
caller surfaces to the LLM so the model knows to copy the content
into a wiki page instead of editing the raw source.

This is the foundation for Karpathy's three-layer LLM-Wiki pattern
(see docs/research/karpathy-llm-wiki.md):

    raw / inbox  ←  immutable, ingest-only
    wiki/*       ←  LLM-maintained, mutable
    schema       ←  prompt-level governance (system_prompts.py)

Reserved folder names ``inbox`` (== NULL by convention) and
``wiki-sources`` / ``wiki-entities`` / ``wiki-concepts`` /
``wiki-synthesis`` are application-level conventions enforced by
``kycai.vault.wiki_layout`` — no DDL needed because they fit the
existing flat-folder regex.

Schema highlights
-----------------
* is_immutable     BOOLEAN NOT NULL DEFAULT false
* Partial index    (user_id) WHERE is_immutable IS TRUE — used by
                   reporting queries ("how many raw sources does this
                   user have?") which would otherwise need a seqscan.

Reversible. Existing rows default to ``false`` so behaviour is unchanged.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0028_user_notes_immutable"
down_revision = "0027_drop_user_cloud_budget_caps"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "user_notes",
        sa.Column(
            "is_immutable",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.create_index(
        "ix_user_notes_user_immutable",
        "user_notes",
        ["user_id"],
        postgresql_where=sa.text("is_immutable IS TRUE"),
    )


def downgrade() -> None:
    op.drop_index(
        "ix_user_notes_user_immutable",
        table_name="user_notes",
    )
    op.drop_column("user_notes", "is_immutable")
