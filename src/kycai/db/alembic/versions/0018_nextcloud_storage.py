"""Phase 12 — Nextcloud per-user storage columns on ``users``.

Adds the four columns that track each enterprise/admin user's
Nextcloud account state:

* ``nextcloud_username`` — local identifier we generate (``tg<tid>``)
  when provisioning. Unique because Nextcloud's userid space is flat.
* ``nextcloud_password_enc`` — Fernet-encrypted random password we
  store the moment we create the user. Used by the bot's WebDAV
  client to authenticate as that user; never shown to the human.
* ``nextcloud_quota_bytes`` — soft mirror of the server-side quota,
  populated at provisioning time and refreshed by ``/cloud status``
  so we can render usage without an OCS round-trip on every reply.
* ``nextcloud_provisioned_at`` — timestamp; ``IS NULL`` flags an
  un-provisioned user so the cloud handlers know to bootstrap before
  any WebDAV op.

All four are nullable so existing rows (free / pro plans) stay
untouched. Provisioning is plan-gated; non-eligible users keep all
four columns NULL forever.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0018_nextcloud_storage"
down_revision = "0017_access_codes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("nextcloud_username", sa.Text(), nullable=True),
    )
    op.add_column(
        "users",
        sa.Column("nextcloud_password_enc", sa.Text(), nullable=True),
    )
    op.add_column(
        "users",
        sa.Column("nextcloud_quota_bytes", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "users",
        sa.Column(
            "nextcloud_provisioned_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
    )
    op.create_unique_constraint(
        "uq_users_nextcloud_username", "users", ["nextcloud_username"]
    )


def downgrade() -> None:
    op.drop_constraint(
        "uq_users_nextcloud_username", "users", type_="unique"
    )
    op.drop_column("users", "nextcloud_provisioned_at")
    op.drop_column("users", "nextcloud_quota_bytes")
    op.drop_column("users", "nextcloud_password_enc")
    op.drop_column("users", "nextcloud_username")
