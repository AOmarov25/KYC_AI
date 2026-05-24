"""user_notes.folder column for flat-folder organisation (Phase 10A)

Revision ID: 0009_user_notes_folder
Revises: 0008_note_chunks
Create Date: 2026-04-22

Adds a single optional ``folder`` text column on ``user_notes`` so users
can group notes one level deep (no nesting). NULL means "inbox" — the
default bucket. Hierarchy is intentionally flat per the locked
architectural decision in the Phase 10 brief; nested paths add
filesystem and UI complexity that we have no demand for yet.

Schema highlights
-----------------
* folder           VARCHAR(100) NULL — normalised lowercase ASCII
                   (validation in kycai.vault.folders) so partial
                   indexes can rely on byte-equality.
* Partial composite index ``(user_id, folder) WHERE deleted_at IS NULL``
  serves both /note list and the "list by folder" filter at once. The
  partial predicate matches the existing index pattern on this table
  (see 0007).

Reversible. No data is rewritten — existing rows get NULL (= inbox)
which matches their current behaviour.
"""

from alembic import op
import sqlalchemy as sa

revision = "0009_user_notes_folder"
down_revision = "0008_note_chunks"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "user_notes",
        sa.Column(
            "folder",
            sa.String(100),
            nullable=True,
            comment="Flat single-level folder name; NULL = inbox (ungrouped)",
        ),
    )

    op.create_index(
        "ix_user_notes_user_folder",
        "user_notes",
        ["user_id", "folder"],
        postgresql_where=sa.text("deleted_at IS NULL"),
    )


def downgrade():
    op.drop_index("ix_user_notes_user_folder", table_name="user_notes")
    op.drop_column("user_notes", "folder")
