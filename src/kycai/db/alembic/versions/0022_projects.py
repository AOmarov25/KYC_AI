"""Phase 17 — projects: folders containing chats.

A project is a logical bucket of chats. When a user is *inside* a
project (``user_profiles.active_project_id`` is non-null) the
``/chats`` listing scopes to that project's chats, ``/chat new``
creates new chats inside the project, and ``chat_recall`` only
searches chats inside the same project. Outside a project (root
mode), only chats with ``project_id IS NULL`` are visible.

Schema:

* ``projects`` — id, user_id, name, created_at, updated_at,
  deleted_at. Soft-delete; on delete chats inside become root
  chats (``project_id`` cleared via ``ON DELETE SET NULL``).
* ``user_chats.project_id`` — nullable FK; NULL means "root chat".
* ``user_profiles.active_project_id`` — nullable FK; NULL means
  "no project active, /chats shows root chats".

No DB-side cap — application layer enforces per-tier limits via
``plans.get_projects_max``.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0022_projects"
down_revision = "0021_user_chats"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "projects",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.Text(), nullable=False),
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
        sa.Column(
            "deleted_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
    )
    op.create_index(
        "idx_projects_user",
        "projects",
        ["user_id", "created_at"],
        postgresql_using="btree",
        postgresql_ops={"created_at": "DESC"},
        postgresql_where=sa.text("deleted_at IS NULL"),
    )

    op.add_column(
        "user_chats",
        sa.Column(
            "project_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("projects.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.create_index(
        "idx_user_chats_project",
        "user_chats",
        ["project_id", "last_used_at"],
        postgresql_using="btree",
        postgresql_ops={"last_used_at": "DESC"},
        postgresql_where=sa.text(
            "deleted_at IS NULL AND project_id IS NOT NULL"
        ),
    )

    op.add_column(
        "user_profiles",
        sa.Column(
            "active_project_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("projects.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("user_profiles", "active_project_id")
    op.drop_index("idx_user_chats_project", table_name="user_chats")
    op.drop_column("user_chats", "project_id")
    op.drop_index("idx_projects_user", table_name="projects")
    op.drop_table("projects")
