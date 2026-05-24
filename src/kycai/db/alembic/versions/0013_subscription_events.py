"""subscription_events table + plan catalog seed (Phase 12)

Revision ID: 0013_subscription_events
Revises: 0012_user_api_keys
Create Date: 2026-04-23

Scope
-----
Phase 12 architectural scope was adapted from the original mega-brief in
Option A (see logs/phase-12-progress.log 2026-04-23): the `invoices`
table the brief proposed would have shadowed the Phase 11 `billing_invoices`
table that already covers the same domain. This migration only adds what
is genuinely missing:

1. `subscription_events` — audit log of plan transitions (user paid,
   tier upgraded, expired, renewed). No equivalent existed; it sits
   alongside Phase 11's `subscriptions` table (current-state row) as
   the event-sourced complement.
2. Seeds `billing_plans` with the two currently-supported tiers
   (`free`, `pro`). `zeroclaw` and `enterprise` are deferred until the
   `user_plan` Postgres enum is extended to include them (a later
   migration, when those tiers are actually ready to sell). The
   `PLAN_TO_TIER` dict in src/kycai/config/plans.py maps these
   surface-level plan codes to the LiteLLM router tiers
   (`chat_50` / `api_100`) — those live in LiteLLM metadata, not the
   Postgres schema.

Schema
------
* `subscription_events.id` — uuid PK.
* `user_id` FK CASCADE — deleting a user drops their history (audit log
  is tied to the user; GDPR-friendly).
* `invoice_id` FK SET NULL — soft link; if the invoice row is hard
  deleted (it shouldn't be — invoices are retained), the event row
  survives with a null reference.
* `event_type` — varchar(32): `plan_upgraded`, `plan_downgraded`,
  `plan_changed`, `plan_expired`, `plan_renewed`. Validated in the
  application layer, not enum-constrained in Postgres (Phase-12
  experience: enum migrations are painful to evolve).
* `old_plan` / `new_plan` — nullable varchar(32) snapshots of plan
  codes at the time of the event. Strings not enum references, so
  readers don't need a join and the log survives plan-code additions
  or removals in config.
* `metadata` — JSONB nullable, free-form for provider-specific context
  (tx hash, admin actor, automation rule, etc.).
* `created_at` — server-side `NOW()` default, timezone-aware.

Indexes
-------
* `ix_subscription_events_user` on `(user_id)` — powers the
  `/billing_history` bot command and per-user event replay.

Seeding (idempotent)
--------------------
Inserts `('free', 0, USD, active=true)` and
`('pro', 3000, USD, active=true)` into `billing_plans` only if the
`code` is not already present. The `amount_minor` is in cents: $30.00 =
3000 minor units. Running this migration on a cluster that already has
these rows is a no-op.

Reversibility
-------------
Downgrade drops the `subscription_events` table. It does **not** remove
the seeded `billing_plans` rows — removing them could break any
`billing_invoices` rows that reference `plan_id`. The operator can
manually delete plan rows with zero invoice references after a
downgrade if they really need to.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0013_subscription_events"
down_revision = "0012_user_api_keys"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "subscription_events",
        sa.Column(
            "id",
            sa.Uuid(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "invoice_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("billing_invoices.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("event_type", sa.String(32), nullable=False),
        sa.Column("old_plan", sa.String(32), nullable=True),
        sa.Column("new_plan", sa.String(32), nullable=True),
        sa.Column("event_metadata", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_subscription_events_user",
        "subscription_events",
        ["user_id"],
    )

    # Seed billing_plans with the two production tiers. Idempotent via
    # ON CONFLICT DO NOTHING on the unique `code` constraint.
    op.execute(
        sa.text(
            """
            INSERT INTO billing_plans (code, price_minor, currency, active)
            VALUES
                ('free', 0, 'USD', TRUE),
                ('pro', 3000, 'USD', TRUE)
            ON CONFLICT (code) DO NOTHING
            """
        )
    )


def downgrade() -> None:
    op.drop_index("ix_subscription_events_user", table_name="subscription_events")
    op.drop_table("subscription_events")
    # Deliberately NOT removing the seeded billing_plans rows — they may
    # now be referenced by billing_invoices. See docstring.
