"""user_api_keys table for Public API authentication (Phase 11A)

Revision ID: 0012_user_api_keys
Revises: 0011_note_revisions
Create Date: 2026-04-22

Stores SHA-256 hashes of issued API keys so the auth layer can verify
bearer tokens of the form ``ck_live_...``. Plaintext keys are shown to
the customer exactly once at creation and never persisted.

Schema highlights
-----------------
* ``user_id`` FK CASCADE — deleting a user drops all their keys.
* ``key_hash`` is the canonical lookup column. ``UNIQUE`` so collisions
  are impossible at the DB layer (belt-and-braces behind SHA-256).
* ``key_prefix`` caches the first 12 chars (``ck_live_xxxx``) for UI
  display — customers need "which one did I create?" without exposing
  the secret.
* ``scopes`` is a PG text[] array using the ``vault:read`` /
  ``vault:write`` / ``vault:admin`` taxonomy. Array over JSONB because
  scope sets are small, flat, and we never need JSON operators on
  them. ``ops:*`` scopes are reserved for JWT and never granted to an
  API key (prevents privilege escalation).
* ``expires_at`` nullable — NULL means "never expires"; set for
  short-lived CI-scoped keys.
* ``revoked_at`` nullable — lookup filters on ``revoked_at IS NULL``.
  We intentionally keep revoked rows (audit trail) rather than
  deleting them.

Indexes
-------
* ``uq_user_api_keys_hash`` — unique on ``key_hash``, the hot-path
  auth query. Also guards against the astronomically-unlikely SHA-256
  collision surfacing a cross-user key.
* ``ix_user_api_keys_user`` — partial on ``(user_id) WHERE
  revoked_at IS NULL``. Covers the "list my active keys" management
  endpoint; revoked rows stay out of the index.
* ``ix_user_api_keys_expires`` — partial on ``(expires_at) WHERE
  expires_at IS NOT NULL AND revoked_at IS NULL``. Powers a future
  auto-revoke scan job without touching never-expires rows.

Reversible.
"""

from alembic import op

revision = "0012_user_api_keys"
down_revision = "0011_note_revisions"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        """
        CREATE TABLE user_api_keys (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id UUID NOT NULL
                REFERENCES users(id) ON DELETE CASCADE,
            name VARCHAR(100) NOT NULL,
            key_prefix VARCHAR(20) NOT NULL,
            key_hash VARCHAR(128) NOT NULL,
            scopes VARCHAR(50)[] NOT NULL
                DEFAULT ARRAY['vault:read','vault:write']::varchar[],
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            last_used_at TIMESTAMPTZ,
            expires_at TIMESTAMPTZ,
            revoked_at TIMESTAMPTZ
        );
        """
    )

    op.execute(
        """
        CREATE UNIQUE INDEX uq_user_api_keys_hash
        ON user_api_keys (key_hash);
        """
    )

    op.execute(
        """
        CREATE INDEX ix_user_api_keys_user
        ON user_api_keys (user_id)
        WHERE revoked_at IS NULL;
        """
    )

    op.execute(
        """
        CREATE INDEX ix_user_api_keys_expires
        ON user_api_keys (expires_at)
        WHERE expires_at IS NOT NULL AND revoked_at IS NULL;
        """
    )


def downgrade():
    op.execute("DROP INDEX IF EXISTS ix_user_api_keys_expires;")
    op.execute("DROP INDEX IF EXISTS ix_user_api_keys_user;")
    op.execute("DROP INDEX IF EXISTS uq_user_api_keys_hash;")
    op.execute("DROP TABLE IF EXISTS user_api_keys;")
