"""note_links table for wikilinks graph (Phase 10B)

Revision ID: 0010_note_links
Revises: 0009_user_notes_folder
Create Date: 2026-04-22

Stores one row per outgoing ``[[wikilink]]`` from a user's note. Matches
the locked architectural decision in the Phase 10 brief: separate table
(user choice A), not a JSONB column on ``user_notes``, because the
backlinks query and broken-link detection both index cleanly off a
normalised row.

Schema highlights
-----------------
* ``source_note_id`` FK CASCADE — deleting a note drops its outgoing
  links so we never point from a stale source.
* ``target_note_id`` FK SET NULL — deleting a note that was linked-to
  turns inbound links into broken links (tracked via ``is_broken``).
  This is how "I deleted foo and now bar has a broken [[foo]]" is
  surfaced to the user.
* ``target_slug`` is the text as written between the brackets, after
  the same ``slugify()`` normalisation the repository uses for note
  slugs. Resolution compares this to ``user_notes.slug`` within the
  same ``user_id``.
* Partial indexes:
  - ``ix_note_links_target`` WHERE target_note_id IS NOT NULL — powers
    the backlinks query ("which notes link TO this one?") without
    having to scan broken links.
  - ``ix_note_links_broken`` WHERE is_broken = TRUE — powers the
    "broken links for this user" maintenance view.
* Unique ``(source_note_id, target_slug)`` prevents re-indexing duplicates
  when the parser dedupes (same slug linked to twice in the same body
  is still one link).

User isolation
--------------
The denormalised ``user_id`` column is load-bearing security: every
lookup in :mod:`kycai.vault.wikilinks` / ``link_indexer`` filters
``note_links.user_id = :current_user`` so a crafted ``[[...]]`` in user
A's body cannot resolve to user B's note id. The FK to
``user_notes(id)`` isn't enough on its own because
``target_note_id = NULL`` (broken) rows still need scoping.

Reversible.
"""

from alembic import op

revision = "0010_note_links"
down_revision = "0009_user_notes_folder"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        """
        CREATE TABLE note_links (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id UUID NOT NULL,
            source_note_id UUID NOT NULL
                REFERENCES user_notes(id) ON DELETE CASCADE,
            target_slug VARCHAR(160) NOT NULL,
            target_note_id UUID
                REFERENCES user_notes(id) ON DELETE SET NULL,
            display_text VARCHAR(255),
            is_broken BOOLEAN NOT NULL DEFAULT FALSE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        """
    )

    # Outgoing-links-per-source scan (used by reindex on edit).
    op.execute(
        """
        CREATE INDEX ix_note_links_source
        ON note_links (source_note_id);
        """
    )

    # Backlinks query: notes that link TO a given note. Partial so
    # broken rows (target_note_id IS NULL) don't bloat the hot index.
    op.execute(
        """
        CREATE INDEX ix_note_links_target
        ON note_links (target_note_id)
        WHERE target_note_id IS NOT NULL;
        """
    )

    # User isolation — required for every lookup; denormalised column
    # lets us filter without joining user_notes.
    op.execute(
        """
        CREATE INDEX ix_note_links_user
        ON note_links (user_id);
        """
    )

    # "Broken links for user X" maintenance view. Partial keeps it tight.
    op.execute(
        """
        CREATE INDEX ix_note_links_broken
        ON note_links (user_id)
        WHERE is_broken = TRUE;
        """
    )

    # Parser may emit duplicate [[slug]] references; dedupe at write time.
    op.execute(
        """
        CREATE UNIQUE INDEX uq_note_links_source_slug
        ON note_links (source_note_id, target_slug);
        """
    )


def downgrade():
    op.execute("DROP INDEX IF EXISTS uq_note_links_source_slug;")
    op.execute("DROP INDEX IF EXISTS ix_note_links_broken;")
    op.execute("DROP INDEX IF EXISTS ix_note_links_user;")
    op.execute("DROP INDEX IF EXISTS ix_note_links_target;")
    op.execute("DROP INDEX IF EXISTS ix_note_links_source;")
    op.execute("DROP TABLE IF EXISTS note_links;")
