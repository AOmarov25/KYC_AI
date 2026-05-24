"""note_revisions table for bounded per-tier history (Phase 10C)

Revision ID: 0011_note_revisions
Revises: 0010_note_links
Create Date: 2026-04-22

Stores a pre-update snapshot of a ``user_notes`` row on every
``update_note`` / ``append_note``. Revision count per note is capped by
the owning user's plan tier (free=5, pro=50, api_100=100,
enterprise=-1 / unlimited with a soft 10000 cap surfaced via alerts).

Schema highlights
-----------------
* ``note_id`` FK CASCADE — deleting a note drops its history. No
  orphan rows, no dangling rollback targets.
* ``user_id`` denormalised so history queries can filter by owner
  without joining ``user_notes``. Load-bearing security, same pattern
  as ``note_links``: a rollback must never surface another user's
  body even if a bug lets two users share a ``note_id``.
* ``revision_num`` is the value of ``user_notes.revision`` at the
  moment this snapshot was taken — i.e. the *pre-update* version.
  Monotonic per note. Unique on ``(note_id, revision_num)`` so retries
  can't double-insert.
* ``body`` is the full text of the note at that revision. We keep the
  simplest possible representation; space is bounded by the tier cap.
* ``folder`` nullable (NULL = inbox at snapshot time) so rollback
  restores the folder placement too.
* Partial/compound indexes:
  - ``ix_note_revisions_note (note_id, revision_num DESC)`` — powers
    "show me the last N revisions of this note" in one index scan.
  - ``ix_note_revisions_user`` — isolation + "how many revisions does
    this user hold" for cost accounting.

User isolation
--------------
Every query in :mod:`kycai.vault.revisions` must filter on
``user_id = current_user``. The FK to ``user_notes(id)`` is not
sufficient on its own — a cross-user rollback would leak another
user's body content, which is the same failure class as a cross-user
wikilink leak and must be rejected at the query boundary.

Reversible.
"""

from alembic import op

revision = "0011_note_revisions"
down_revision = "0010_note_links"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        """
        CREATE TABLE note_revisions (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            note_id UUID NOT NULL
                REFERENCES user_notes(id) ON DELETE CASCADE,
            user_id UUID NOT NULL,
            revision_num INTEGER NOT NULL,
            title VARCHAR(255) NOT NULL,
            body TEXT NOT NULL,
            tags JSONB NOT NULL DEFAULT '[]'::jsonb,
            folder VARCHAR(100),
            size_bytes INTEGER NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        """
    )

    # History list: "last N revisions for this note", newest-first.
    op.execute(
        """
        CREATE INDEX ix_note_revisions_note
        ON note_revisions (note_id, revision_num DESC);
        """
    )

    # User-scope lookups for isolation + tier-cost accounting.
    op.execute(
        """
        CREATE INDEX ix_note_revisions_user
        ON note_revisions (user_id);
        """
    )

    # Defensive: the creation path computes revision_num from
    # user_notes.revision and is single-writer per note, but if a retry
    # ever races we want the DB to refuse the duplicate instead of
    # silently doubling the history count.
    op.execute(
        """
        CREATE UNIQUE INDEX uq_note_revisions_unique
        ON note_revisions (note_id, revision_num);
        """
    )


def downgrade():
    op.execute("DROP INDEX IF EXISTS uq_note_revisions_unique;")
    op.execute("DROP INDEX IF EXISTS ix_note_revisions_user;")
    op.execute("DROP INDEX IF EXISTS ix_note_revisions_note;")
    op.execute("DROP TABLE IF EXISTS note_revisions;")
