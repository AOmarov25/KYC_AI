"""Phase I1 — cloud integrations schema.

Two tables that back the 6-provider OAuth track
(Drive / Dropbox / OneDrive / Box / GitHub / Slack):

* ``cloud_connections`` — one row per ``(user_tid, provider, account_id)``.
  Holds the OAuth refresh token (Fernet-encrypted via the existing
  ``token_encryption_key(s)`` chain — same as the Phase 12 Nextcloud
  password column) plus the cached access token + expiry so we don't
  re-derive it on every call. ``account_id`` is the provider-native user
  identifier; ``account_label`` is a display string (email / handle) and
  is purely cosmetic. ``scopes`` is the granted scope list, used to
  detect re-consent needs across V1 → V2 scope additions.

* ``cloud_ingest_subscriptions`` — per-folder / per-repo / per-channel
  sync subscription, used by the Phase I7 RAG ingest worker. ``cursor``
  is an opaque per-provider delta token (Drive ``pageToken``, Dropbox
  ``cursor``, OneDrive delta token, GitHub ``since`` timestamp, Slack
  ``oldest`` ts). ``next_sync_at`` is the polling trigger; the worker
  picks rows ``WHERE next_sync_at <= NOW() AND status = 'active'`` with
  ``SKIP LOCKED``.

ORM additions to ``models.py`` are deliberately deferred until the
``rename`` and ``feat/group-chats`` branches land on ``master`` (see
``docs/plans/cloud-integrations.md`` §6).  In the meantime the
integrations layer talks to these tables via a raw-SQL repository.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0031_cloud_integrations"
down_revision = "0030_access_code_referral"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "cloud_connections",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "user_tid",
            sa.BigInteger(),
            sa.ForeignKey("users.tid", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "provider",
            sa.Enum(
                "gdrive",
                "dropbox",
                "onedrive",
                "box",
                "github",
                "slack",
                name="cloud_provider_enum",
            ),
            nullable=False,
        ),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.Column("account_label", sa.Text(), nullable=True),
        sa.Column("refresh_token_enc", sa.LargeBinary(), nullable=False),
        sa.Column("access_token_enc", sa.LargeBinary(), nullable=True),
        sa.Column(
            "access_expires_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        sa.Column(
            "scopes",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default="{}",
        ),
        sa.Column(
            "status",
            sa.Text(),
            nullable=False,
            server_default="active",
        ),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.UniqueConstraint(
            "user_tid",
            "provider",
            "account_id",
            name="uq_cloud_connections_user_provider_account",
        ),
    )
    op.create_index(
        "ix_cloud_connections_active",
        "cloud_connections",
        ["user_tid", "provider"],
        postgresql_where=sa.text("status = 'active'"),
    )
    op.create_index(
        "ix_cloud_connections_refresh_due",
        "cloud_connections",
        ["access_expires_at"],
        postgresql_where=sa.text(
            "status = 'active' AND access_expires_at IS NOT NULL"
        ),
    )

    op.create_table(
        "cloud_ingest_subscriptions",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "connection_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("cloud_connections.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("user_tid", sa.BigInteger(), nullable=False),
        sa.Column("resource_kind", sa.Text(), nullable=False),
        sa.Column("resource_id", sa.Text(), nullable=False),
        sa.Column("resource_label", sa.Text(), nullable=True),
        sa.Column(
            "last_synced_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        sa.Column(
            "next_sync_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.Column("cursor", sa.Text(), nullable=True),
        sa.Column(
            "error_count",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "status",
            sa.Text(),
            nullable=False,
            server_default="active",
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.UniqueConstraint(
            "connection_id",
            "resource_kind",
            "resource_id",
            name="uq_cloud_ingest_resource",
        ),
    )
    op.create_index(
        "ix_cloud_ingest_due",
        "cloud_ingest_subscriptions",
        ["next_sync_at"],
        postgresql_where=sa.text("status = 'active'"),
    )


def downgrade() -> None:
    op.drop_index(
        "ix_cloud_ingest_due", table_name="cloud_ingest_subscriptions"
    )
    op.drop_table("cloud_ingest_subscriptions")
    op.drop_index(
        "ix_cloud_connections_refresh_due", table_name="cloud_connections"
    )
    op.drop_index(
        "ix_cloud_connections_active", table_name="cloud_connections"
    )
    op.drop_table("cloud_connections")
    op.execute("DROP TYPE cloud_provider_enum")
