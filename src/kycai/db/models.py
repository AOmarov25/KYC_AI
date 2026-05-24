"""SQLAlchemy ORM models — mirror of the SQL schema in migrations/.

Rules:
- No business logic.
- Type hints match the DB column types.
- Enum `create_type=False` because types are created by SQL migrations.
- Server defaults mirror SQL DEFAULT expressions.
"""

from __future__ import annotations

import decimal
import enum
import uuid
from datetime import date, datetime
from typing import Any

import sqlalchemy as sa
from pgvector.sqlalchemy import Vector
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from kycai.db.base import Base


# ── Python enums ──────────────────────────────────────────────────────────────


class UserRole(enum.StrEnum):
    admin = "admin"
    user = "user"


class UserPlan(enum.StrEnum):
    free = "free"
    pro = "pro"
    zeroclaw = "zeroclaw"
    enterprise = "enterprise"
    # ``admin`` was added out-of-band to the DB enum by the Phase-C0
    # admin sync job and is the plan carried by :data:`ADMIN_TELEGRAM_IDS`
    # rows. Listing it here lets ORM reads round-trip without the
    # ``LookupError: 'admin' is not among the defined enum values``.
    admin = "admin"


class ReferralStatus(enum.StrEnum):
    pending = "pending"
    qualified = "qualified"
    rejected = "rejected"
    blocked = "blocked"


class AccessStatus(enum.StrEnum):
    pending = "pending"
    approved = "approved"
    denied = "denied"


class ModelPreference(enum.StrEnum):
    auto = "auto"
    chat = "chat"
    coder = "coder"


# ── Shared SA enum factory ────────────────────────────────────────────────────


def _pg_enum(py_enum: type[enum.Enum], name: str) -> sa.Enum:
    return sa.Enum(py_enum, name=name, create_type=False)


# ── users ─────────────────────────────────────────────────────────────────────


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    telegram_id: Mapped[int | None] = mapped_column(sa.BigInteger, unique=True, index=True)

    role: Mapped[UserRole] = mapped_column(
        _pg_enum(UserRole, "user_role"),
        nullable=False,
        default=UserRole.user,
        server_default="user",
    )
    plan: Mapped[UserPlan] = mapped_column(
        _pg_enum(UserPlan, "user_plan"),
        nullable=False,
        default=UserPlan.free,
        server_default="free",
    )

    is_active: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=True, server_default=sa.true()
    )

    # ``trial_expires_at`` is set when the user redeems an access code
    # (closed-test onboarding, migration 0017). Non-null ⇒ trial user;
    # the revert job reverts ``plan`` to ``free`` once this timestamp
    # is in the past. Paid-enterprise users keep this NULL so the revert
    # job never touches them.
    trial_expires_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )

    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )

    # LiteLLM multi-tenant plumbing — nullable until Gate-1 provisioning
    # assigns them. See docs/ops/USAGE_TRACKING_PLAN.md. Unique when set.
    litellm_virtual_key_id: Mapped[str | None] = mapped_column(
        sa.Text, unique=True, nullable=True
    )
    litellm_team_id: Mapped[str | None] = mapped_column(sa.Text, nullable=True)

    # Phase 12 — per-user encrypted Nextcloud storage. Provisioned on
    # demand for enterprise/admin tiers. ``nextcloud_password_enc`` is
    # encrypted via ``crypto.tokens.encrypt_token`` (same Fernet scheme
    # as the LiteLLM key column). ``nextcloud_quota_bytes`` mirrors the
    # server-side quota for fast UX display in /cloud without an
    # OCS round-trip.
    nextcloud_username: Mapped[str | None] = mapped_column(
        sa.Text, unique=True, nullable=True
    )
    nextcloud_password_enc: Mapped[str | None] = mapped_column(
        sa.Text, nullable=True
    )
    nextcloud_quota_bytes: Mapped[int | None] = mapped_column(
        sa.BigInteger, nullable=True
    )
    nextcloud_provisioned_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )

    profile: Mapped["UserProfile | None"] = relationship(
        back_populates="user", uselist=False, cascade="all, delete-orphan"
    )
    settings: Mapped["UserSettings | None"] = relationship(
        back_populates="user", uselist=False, cascade="all, delete-orphan"
    )
    embeddings: Mapped[list["Embedding"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    notes: Mapped[list["UserNote"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    subscriptions: Mapped[list["Subscription"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    billing_invoices: Mapped[list["BillingInvoice"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    zeroclaw_instances: Mapped[list["ZeroClawInstance"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    referral_code: Mapped["UserReferralCode | None"] = relationship(
        back_populates="user", uselist=False, cascade="all, delete-orphan"
    )
    referrals_as_referrer: Mapped[list["Referral"]] = relationship(
        foreign_keys="Referral.referrer_user_id",
        back_populates="referrer",
        cascade="all, delete-orphan",
    )
    referral_as_referee: Mapped["Referral | None"] = relationship(
        foreign_keys="Referral.referee_user_id",
        back_populates="referee",
        uselist=False,
        cascade="all, delete-orphan",
    )


# ── user_profiles ─────────────────────────────────────────────────────────────


class UserProfile(Base):
    __tablename__ = "user_profiles"

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
    )

    display_name: Mapped[str] = mapped_column(sa.String(40), nullable=False)
    birth_date: Mapped[date | None] = mapped_column(sa.Date)

    timezone: Mapped[str] = mapped_column(
        sa.String(64), nullable=False, default="UTC", server_default="UTC"
    )
    language: Mapped[str] = mapped_column(
        sa.String(8), nullable=False, default="ru", server_default="ru"
    )

    goals: Mapped[str | None] = mapped_column(sa.Text)

    preferences: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )

    notes: Mapped[str | None] = mapped_column(sa.Text)

    # Phase 15 — user-editable preferences blob (think: ChatGPT-style
    # custom instructions). Appended to the system prompt below the
    # bot's own rules, so the LLM treats it as preferences rather
    # than policy. Cap enforced at application layer
    # (``kycai.profile.memory.MEMORY_MAX_CHARS``).
    user_memory: Mapped[str | None] = mapped_column(sa.Text, nullable=True)

    # Phase 16 — pointer to the user's currently-active chat in
    # ``user_chats``. NULL means "no chats yet" (first-time user) or
    # the active chat was deleted (FK is ON DELETE SET NULL). The
    # /chat handler is responsible for materialising the row when it
    # finds NULL — the LLM handlers themselves never write here.
    active_chat_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("user_chats.id", ondelete="SET NULL"),
        nullable=True,
    )

    # Phase 17 — pointer to the user's currently-active *project*
    # (folder of chats). NULL = "root" mode: /chats shows only chats
    # with project_id IS NULL. Set = scoped mode: /chats and
    # chat_recall filter to chats inside this project. Soft-deleting
    # the project clears this pointer via the FK ON DELETE SET NULL.
    active_project_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("projects.id", ondelete="SET NULL"),
        nullable=True,
    )

    onboarding_complete: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.false()
    )

    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )

    user: Mapped["User"] = relationship(back_populates="profile")


# ── user_settings ─────────────────────────────────────────────────────────────


class UserSettings(Base):
    __tablename__ = "user_settings"

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
    )

    model_preference: Mapped[ModelPreference] = mapped_column(
        _pg_enum(ModelPreference, "model_preference"),
        nullable=False,
        default=ModelPreference.auto,
        server_default="auto",
    )

    rag_enabled: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=True, server_default=sa.true()
    )
    voice_enabled: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.false()
    )

    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )

    user: Mapped["User"] = relationship(back_populates="settings")


# ── embeddings ────────────────────────────────────────────────────────────────


class Embedding(Base):
    __tablename__ = "embeddings"
    __table_args__ = (sa.UniqueConstraint("user_id", "content_hash"),)

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    content: Mapped[str] = mapped_column(sa.Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(sa.String(64), nullable=False)

    embedding: Mapped[list[float] | None] = mapped_column(Vector(1536), nullable=True)

    source: Mapped[str | None] = mapped_column(sa.String(255))

    metadata_: Mapped[dict[str, Any]] = mapped_column(
        "metadata",
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )

    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )

    user: Mapped["User"] = relationship(back_populates="embeddings")


# ── user_notes (Obsidian vault — Phase 8A) ────────────────────────────────────


class UserNote(Base):
    """Obsidian-style note stored in the per-user vault.

    The file on disk lives at `workspace/{telegram_id}/vault/{slug}.md` and is
    the authoritative source for body + frontmatter. This row is the queryable
    index: it mirrors slug/title/tags for listing + search, carries the
    `revision` counter used for optimistic locking, and caches `size_bytes`
    so tier-limit checks never need to stat() the file.
    """

    __tablename__ = "user_notes"

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    slug: Mapped[str] = mapped_column(sa.String(160), nullable=False)
    title: Mapped[str] = mapped_column(sa.String(255), nullable=False)
    tags: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    path: Mapped[str] = mapped_column(sa.Text, nullable=False)
    revision: Mapped[int] = mapped_column(
        sa.Integer, nullable=False, default=1, server_default=text("1")
    )
    size_bytes: Mapped[int] = mapped_column(
        sa.Integer, nullable=False, default=0, server_default=text("0")
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=text("NOW()"),
        onupdate=text("NOW()"),
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )
    # Phase 10A — single-level flat folder, NULL = inbox.
    folder: Mapped[str | None] = mapped_column(
        sa.String(100), nullable=True
    )
    # Phase 26A (2026-04-27) — Karpathy-style raw-source immutability.
    # When true the repository's update / append / delete / move
    # guards refuse to mutate this row. Set by ``vault_ingest_url``
    # so a freshly-ingested article cannot be accidentally rewritten;
    # the LLM instead synthesises wiki pages and links back via
    # wikilinks.
    is_immutable: Mapped[bool] = mapped_column(
        sa.Boolean,
        nullable=False,
        default=False,
        server_default=sa.text("false"),
    )

    user: Mapped["User"] = relationship(back_populates="notes")

    @property
    def is_deleted(self) -> bool:
        return self.deleted_at is not None

    def __repr__(self) -> str:  # pragma: no cover - debug helper
        return (
            f"<UserNote(id={self.id}, user_id={self.user_id}, "
            f"slug={self.slug!r}, rev={self.revision})>"
        )


# ── note_chunks (RAG index — Phase 8B) ────────────────────────────────────────


class NoteChunk(Base):
    """Chunked, embedded slice of a UserNote — drives hybrid RAG search.

    One row per chunk. ``revision`` ties the chunk to the note revision it
    was produced from; when a note is updated the old rows are tombstoned
    (not deleted) and a fresh batch for the new revision is inserted.
    Tombstones let concurrent searches against the previous revision keep
    working and simplify retention cleanup.

    ``content_tsv`` is populated by a DB trigger (``update_note_chunks_tsv``)
    on insert/update so Python callers never need to recompute it. The
    embedding column is nullable because embedding can fail transiently;
    the indexer backfills via retry.
    """

    __tablename__ = "note_chunks"
    __table_args__ = (
        sa.UniqueConstraint(
            "note_id", "revision", "chunk_index", name="uq_note_chunks_revision"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    note_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("user_notes.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        nullable=False,
        index=True,
    )
    chunk_index: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    revision: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    content: Mapped[str] = mapped_column(sa.Text, nullable=False)
    heading_path: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    token_count: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    embedding: Mapped[list[float] | None] = mapped_column(
        Vector(1024), nullable=True
    )
    # content_tsv is managed by the update_note_chunks_tsv() trigger; we
    # expose it as raw SQL in search queries rather than an ORM attribute.
    is_tombstoned: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=text("NOW()"),
    )
    tombstoned_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )


# ── note_links (wikilinks graph — Phase 10B) ─────────────────────────────────


class NoteLink(Base):
    """One outgoing ``[[wikilink]]`` from a user's note.

    Emitted by :mod:`kycai.vault.link_indexer` whenever a note is
    created or updated. ``target_slug`` is the bracketed text after
    ``slugify()``; ``target_note_id`` is set when the slug resolves to
    another note owned by the same user, or NULL when the link is
    broken (the target either doesn't exist yet or was deleted).
    ``is_broken`` is a denormalised mirror of ``target_note_id IS NULL``
    so partial indexes can use it without an expression predicate.

    Security
    --------
    ``user_id`` is denormalised onto this row and every query must
    filter on it. The FK to ``user_notes(id)`` isn't enough: broken
    rows (``target_note_id = NULL``) still need user scoping so a
    crafted ``[[...]]`` in user A's body can never resolve to a note
    owned by user B, even transiently.
    """

    __tablename__ = "note_links"

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        nullable=False,
        index=True,
    )
    source_note_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("user_notes.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    target_slug: Mapped[str] = mapped_column(sa.String(160), nullable=False)
    target_note_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("user_notes.id", ondelete="SET NULL"),
        nullable=True,
    )
    display_text: Mapped[str | None] = mapped_column(
        sa.String(255), nullable=True
    )
    is_broken: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )

    def __repr__(self) -> str:  # pragma: no cover - debug helper
        state = "broken" if self.is_broken else "resolved"
        return (
            f"<NoteLink(source={self.source_note_id}, "
            f"target_slug={self.target_slug!r}, {state})>"
        )


# ── note_revisions (bounded per-tier history — Phase 10C) ────────────────────


class NoteRevision(Base):
    """Pre-update snapshot of a ``user_notes`` row (Phase 10C).

    One row per historical state. Inserted by :mod:`kycai.vault.revisions`
    before an ``update_note`` / ``append_note`` overwrites the file on
    disk, then pruned per the owning user's tier cap
    (``get_vault_revisions_limit``).

    Security
    --------
    ``user_id`` is denormalised and every query must filter on it. A
    rollback path reading another user's revision would leak body
    content just as badly as a cross-user wikilink resolution, so the
    same "filter at the query boundary" rule from ``NoteLink``
    applies here. The FK to ``user_notes(id)`` alone is not sufficient.

    Rollback semantics
    ------------------
    Rolling back to revision *r* copies revision *r*'s body/title/tags
    /folder back onto the note and bumps ``user_notes.revision`` —
    which in turn snapshots the pre-rollback state, so rolling forward
    stays possible. Revisions between are never deleted by a rollback.
    """

    __tablename__ = "note_revisions"

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    note_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("user_notes.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        nullable=False,
        index=True,
    )
    revision_num: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    title: Mapped[str] = mapped_column(sa.String(255), nullable=False)
    body: Mapped[str] = mapped_column(sa.Text, nullable=False)
    tags: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    folder: Mapped[str | None] = mapped_column(
        sa.String(100), nullable=True
    )
    size_bytes: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )

    def __repr__(self) -> str:  # pragma: no cover - debug helper
        return (
            f"<NoteRevision(note={self.note_id}, "
            f"rev={self.revision_num}, size={self.size_bytes}b)>"
        )


# ── user_api_keys (Public API — Phase 11A) ───────────────────────────────────


class UserApiKey(Base):
    """Hashed API key issued to a user for the public REST API.

    The full ``ck_live_...`` secret is shown to the customer once at
    creation and never stored. ``key_hash`` is a plain SHA-256 digest
    of the UTF-8 bytes of the secret; lookup at auth time hashes the
    presented bearer and compares against the unique index.

    Scope taxonomy (Phase 11A)
    --------------------------
    * ``vault:read`` — GET on vault resources.
    * ``vault:write`` — mutating vault ops (create/update/delete/rollback).
    * ``vault:admin`` — required to list/create/revoke API keys through
      the v1 management endpoints.

    ``ops:*`` scopes are reserved for JWT; API keys never carry them.

    Revocation & expiry
    -------------------
    ``revoked_at`` non-null fails auth immediately. ``expires_at`` is a
    soft cap on key lifetime — NULL means "no built-in expiry".
    Rows are kept after revocation for audit, filtered out of the
    partial index ``ix_user_api_keys_user`` so management-endpoint
    listings stay small.
    """

    __tablename__ = "user_api_keys"

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(sa.String(100), nullable=False)
    key_prefix: Mapped[str] = mapped_column(sa.String(20), nullable=False)
    key_hash: Mapped[str] = mapped_column(sa.String(128), nullable=False, unique=True)
    scopes: Mapped[list[str]] = mapped_column(
        ARRAY(sa.String(50)),
        nullable=False,
        server_default=text("ARRAY['vault:read','vault:write']::varchar[]"),
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )
    last_used_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )
    expires_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )

    @property
    def is_revoked(self) -> bool:
        return self.revoked_at is not None

    def is_expired(self, now: datetime) -> bool:
        """Return True if *now* is past this key's expiry (if any)."""
        return self.expires_at is not None and self.expires_at < now

    def __repr__(self) -> str:  # pragma: no cover - debug helper
        state = "revoked" if self.is_revoked else "active"
        return (
            f"<UserApiKey(id={self.id}, user={self.user_id}, "
            f"prefix={self.key_prefix!r}, {state})>"
        )


# ── user_access ───────────────────────────────────────────────────────────────


class UserAccess(Base):
    __tablename__ = "user_access"

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )

    telegram_id: Mapped[int] = mapped_column(sa.BigInteger, nullable=False, unique=True, index=True)

    status: Mapped[AccessStatus] = mapped_column(
        _pg_enum(AccessStatus, "access_status"),
        nullable=False,
        default=AccessStatus.pending,
        server_default="pending",
        index=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )

    approved_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    approved_by: Mapped[int | None] = mapped_column(sa.BigInteger)
    last_pairing_code: Mapped[str | None] = mapped_column(sa.String(16))


# ── zeroclaw_instances ────────────────────────────────────────────────────────


class ZeroClawInstance(Base):
    __tablename__ = "zeroclaw_instances"

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )

    telegram_token_enc: Mapped[bytes] = mapped_column(sa.LargeBinary, nullable=False)
    bot_username: Mapped[str | None] = mapped_column(sa.String(64))
    container_id: Mapped[str | None] = mapped_column(sa.String(128))

    status: Mapped[str] = mapped_column(sa.String(16), server_default="creating")

    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    last_active_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=text("now()")
    )

    user: Mapped["User"] = relationship(back_populates="zeroclaw_instances")


# ── subscriptions ────────────────────────────────────────────────────────────


class Subscription(Base):
    __tablename__ = "subscriptions"

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )

    plan: Mapped[str] = mapped_column(sa.String(16), nullable=False)

    started_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    expires_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))

    active: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=True, server_default=sa.true()
    )

    user: Mapped["User"] = relationship(back_populates="subscriptions")


# ── billing domain (0002 migration) ─────────────────────────────────────────


class BillingPlan(Base):
    __tablename__ = "billing_plans"

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    code: Mapped[str] = mapped_column(sa.String(64), nullable=False, unique=True)
    price_minor: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    currency: Mapped[str] = mapped_column(sa.String(8), nullable=False)
    active: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=True, server_default=sa.true()
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )

    invoices: Mapped[list["BillingInvoice"]] = relationship(back_populates="plan")


class BillingInvoice(Base):
    __tablename__ = "billing_invoices"

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    plan_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("billing_plans.id", ondelete="RESTRICT"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    amount_minor: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    currency: Mapped[str] = mapped_column(sa.String(8), nullable=False)
    issued_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )
    due_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    paid_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))

    user: Mapped["User"] = relationship(back_populates="billing_invoices")
    plan: Mapped["BillingPlan"] = relationship(back_populates="invoices")
    transactions: Mapped[list["BillingTransaction"]] = relationship(
        back_populates="invoice", cascade="all, delete-orphan"
    )


class BillingTransaction(Base):
    __tablename__ = "billing_transactions"
    __table_args__ = (
        sa.UniqueConstraint(
            "provider",
            "provider_tx_id",
            "from_address",
            name="uq_billing_provider_tx_from",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    invoice_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("billing_invoices.id", ondelete="CASCADE"),
        nullable=False,
    )
    provider: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    provider_tx_id: Mapped[str] = mapped_column(sa.String(128), nullable=False)
    from_address: Mapped[str] = mapped_column(sa.String(128), nullable=False, server_default="")
    status: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    amount_minor: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    currency: Mapped[str] = mapped_column(sa.String(8), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )

    invoice: Mapped["BillingInvoice"] = relationship(back_populates="transactions")


class UserReferralCode(Base):
    __tablename__ = "user_referral_codes"

    user_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    referral_code: Mapped[str] = mapped_column(sa.String(32), nullable=False, unique=True)
    is_active: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=True, server_default=sa.true()
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )

    user: Mapped["User"] = relationship(back_populates="referral_code")


class Referral(Base):
    __tablename__ = "referrals"
    __table_args__ = (sa.UniqueConstraint("referee_user_id", name="uq_referrals_referee_user_id"),)

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    referrer_user_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    referee_user_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    referral_code: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    status: Mapped[ReferralStatus] = mapped_column(
        _pg_enum(ReferralStatus, "referral_status"),
        nullable=False,
        default=ReferralStatus.pending,
        server_default="pending",
    )
    qualified_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )

    referrer: Mapped["User"] = relationship(
        foreign_keys=[referrer_user_id],
        back_populates="referrals_as_referrer",
    )
    referee: Mapped["User"] = relationship(
        foreign_keys=[referee_user_id],
        back_populates="referral_as_referee",
    )
    rewards: Mapped[list["ReferralReward"]] = relationship(
        back_populates="referral",
        cascade="all, delete-orphan",
    )


class ReferralReward(Base):
    __tablename__ = "referral_rewards"
    __table_args__ = (
        sa.UniqueConstraint("idempotency_key", name="uq_referral_rewards_idempotency"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    referral_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("referrals.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    reward_type: Mapped[str] = mapped_column(
        sa.String(32), nullable=False, server_default="pro_days"
    )
    reward_value: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(sa.String(128), nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )

    referral: Mapped["Referral"] = relationship(back_populates="rewards")


# ── Phase 12 — subscription events (audit log) ────────────────────────────────


class SubscriptionEvent(Base):
    """Audit log of user plan transitions (Phase 12).

    Sits alongside :class:`BillingInvoice` (the pending/paid ledger) and
    the Phase 11 ``subscriptions`` table (current active subscription).
    Emitted whenever :func:`kycai.billing.tier_upgrade.upgrade_user_tier`
    mutates a user's plan, regardless of trigger (paid webhook, manual
    admin, auto-expire cron). ``event_metadata`` carries provider-specific
    context (tx hash, admin actor id, automation-rule name, etc.) and
    intentionally allows free-form JSON rather than column additions —
    future event types can extend the shape without migrations.
    """

    __tablename__ = "subscription_events"

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    invoice_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("billing_invoices.id", ondelete="SET NULL"),
        nullable=True,
    )
    event_type: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    old_plan: Mapped[str | None] = mapped_column(sa.String(32), nullable=True)
    new_plan: Mapped[str | None] = mapped_column(sa.String(32), nullable=True)
    event_metadata: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )


# ── Phase C.0 — sub-agent framework runs ──────────────────────────────────


class SubAgentRun(Base):
    """One row per sub-agent execution (Phase C.0 ships ``planner``).

    Populated best-effort by ``kycai.agents.subagent.run_subagent``
    when the caller provides a session_factory. No foreign keys point
    into this table; downgrade is a straight drop.
    """

    __tablename__ = "subagent_runs"

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
    )
    parent_turn_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(as_uuid=True),
        nullable=True,
    )
    subagent_type: Mapped[str] = mapped_column(sa.String(50), nullable=False)
    task_preview: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    success: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, server_default=text("false")
    )
    iterations_used: Mapped[int] = mapped_column(
        sa.Integer, nullable=False, server_default=text("0")
    )
    tokens_in: Mapped[int] = mapped_column(
        sa.Integer, nullable=False, server_default=text("0")
    )
    tokens_out: Mapped[int] = mapped_column(
        sa.Integer, nullable=False, server_default=text("0")
    )
    latency_ms: Mapped[int] = mapped_column(
        sa.Integer, nullable=False, server_default=text("0")
    )
    error: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=text("NOW()"),
    )


# ── Phase B.3 / Stage 5.0 — cloud (OpenRouter) budget + call log ───────────


class UserCloudBudget(Base):
    """Per-user cloud-tier daily + monthly USD caps and running totals.

    Table created by Alembic 0015; the ORM mapping is added here in the
    Level-1 follow-up session that wires the post-call cost-tracking
    writer (Stage 5.0 prerequisite before cloud routing can ship).

    Reset strategy is embedded in the atomic upsert in
    ``kycai.llm.cloud_cost.record_cloud_call`` — ``used_today_usd`` is
    zeroed whenever ``reset_day < CURRENT_DATE`` and ``used_month_usd``
    whenever the stored month differs from the current one.
    """

    __tablename__ = "user_cloud_budget"

    user_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
        nullable=False,
    )
    # daily_cap_usd / monthly_cap_usd dropped in migration 0027 — gate
    # reads caps from kycai.config.plans.TIER_CLOUD_MATRIX, not from DB.
    used_today_usd: Mapped[decimal.Decimal] = mapped_column(
        sa.Numeric(8, 4), nullable=False, server_default=text("0")
    )
    used_month_usd: Mapped[decimal.Decimal] = mapped_column(
        sa.Numeric(8, 4), nullable=False, server_default=text("0")
    )
    reset_day: Mapped[date] = mapped_column(
        sa.Date(), nullable=False, server_default=text("CURRENT_DATE")
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )


class CloudCallLog(Base):
    """Append-only log of every cloud inference turn.

    Table created by Alembic 0015; ORM mapping added in the Level-1
    follow-up alongside the budget writer. ``or_gen_id`` preserves the
    OpenRouter generation id so per-call auditing / refund-disputes
    stay tractable.
    """

    __tablename__ = "cloud_call_log"

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=True,
    )
    turn_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(as_uuid=True), nullable=True
    )
    model_alias: Mapped[str] = mapped_column(sa.String(50), nullable=False)
    or_model_id: Mapped[str | None] = mapped_column(sa.String(120), nullable=True)
    or_gen_id: Mapped[str | None] = mapped_column(sa.String(120), nullable=True)
    input_tokens: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    cost_usd: Mapped[decimal.Decimal | None] = mapped_column(
        sa.Numeric(10, 8), nullable=True
    )
    latency_ms: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    api_surface: Mapped[str | None] = mapped_column(sa.String(20), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )


class AccessCode(Base):
    """Closed-test access code (migration 0017_access_codes).

    Admins mint codes via ``/admin code create``; the plaintext is
    returned once in the admin's Telegram reply and never persisted —
    only the SHA-256 hash lives here. A code is ``active`` until
    either ``current_uses >= max_uses`` (flips to ``used``),
    ``expires_at`` passes (flips to ``expired``), or an admin revokes
    it (``revoked``).
    """

    __tablename__ = "access_codes"

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    code_hash: Mapped[bytes] = mapped_column(
        sa.LargeBinary(length=32), nullable=False, unique=True
    )
    status: Mapped[str] = mapped_column(
        sa.String(16), nullable=False, default="active", server_default=text("'active'")
    )
    max_uses: Mapped[int] = mapped_column(
        sa.Integer, nullable=False, default=1, server_default=text("1")
    )
    current_uses: Mapped[int] = mapped_column(
        sa.Integer, nullable=False, default=0, server_default=text("0")
    )
    expires_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )
    created_by_tid: Mapped[int | None] = mapped_column(sa.BigInteger, nullable=True)
    pending_referral_code: Mapped[str | None] = mapped_column(
        sa.String(32), nullable=True
    )
    pending_referral_applied_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )


class AccessCodeAttempt(Base):
    """Audit row for every code redemption attempt (success or not).

    Used by :func:`kycai.access.codes.is_rate_limited` to throttle
    brute-force attempts: 5 attempts within 10 minutes temporarily
    locks the user out.
    """

    __tablename__ = "access_code_attempts"

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    telegram_id: Mapped[int] = mapped_column(sa.BigInteger, nullable=False)
    success: Mapped[bool] = mapped_column(sa.Boolean, nullable=False)
    reason: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )


class ResearchSession(Base):
    """Persistent record of one ``/research`` session — audit + quota
    enforcement. The Telegram handler caches the live FSM state in
    Redis (24 h TTL); this table is the durable trail."""

    __tablename__ = "research_sessions"

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    tid: Mapped[int] = mapped_column(sa.BigInteger, nullable=False)
    question: Mapped[str] = mapped_column(sa.Text, nullable=False)
    plan: Mapped[Any | None] = mapped_column(JSONB, nullable=True)
    state: Mapped[str] = mapped_column(
        sa.Text, nullable=False, server_default=text("'started'")
    )
    started_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )
    delivery_format: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    clarify_iterations: Mapped[int] = mapped_column(sa.Integer, server_default="0")
    sources_found: Mapped[int] = mapped_column(sa.Integer, server_default="0")
    sources_fetched: Mapped[int] = mapped_column(sa.Integer, server_default="0")
    total_tokens_in: Mapped[int] = mapped_column(sa.Integer, server_default="0")
    total_tokens_out: Mapped[int] = mapped_column(sa.Integer, server_default="0")
    success: Mapped[bool | None] = mapped_column(sa.Boolean, nullable=True)
    error: Mapped[str | None] = mapped_column(sa.Text, nullable=True)


class UserChat(Base):
    """One logical conversation thread per user. Phase 16."""

    __tablename__ = "user_chats"

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    title: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    summary: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )
    last_used_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )
    message_count: Mapped[int] = mapped_column(
        sa.Integer, nullable=False, server_default="0"
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )
    # Phase 17 — folder this chat lives in. NULL = root chat
    # (visible only when the user is in root mode, i.e.
    # ``user_profiles.active_project_id IS NULL``).
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("projects.id", ondelete="SET NULL"),
        nullable=True,
    )
    # Phase 18 — chat-level context prompt. Like the bot's system
    # prompt but user-set and lower priority. Cap enforced at the
    # application layer (``context.CONTEXT_PROMPT_MAX_CHARS``).
    context_prompt: Mapped[str | None] = mapped_column(
        sa.Text, nullable=True
    )
    # Phase 19 — temporary chat flag. True ⇒ hard-deleted on next
    # switch (cascade drops chat_messages too). Auto-name + switch-
    # summary are skipped for temp chats; the LLM is told not to
    # auto-save anything to /memory, vault, or cloud while inside.
    is_temporary: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, server_default=sa.false(), default=False
    )
    # Phase 20 — isolated chat flag. True ⇒ the agent loop runs
    # with ONLY the bot system prompt + chat history (no /memory,
    # no profile, no context_prompt, no vault, no cloud, no
    # cross-chat recall, no microsandbox). Persists across
    # switches — independent of ``is_temporary``.
    is_isolated: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, server_default=sa.false(), default=False
    )


class ChatMessage(Base):
    """One user/assistant turn. Phase 16. Application-layer trim
    keeps at most 1000 per chat (oldest dropped)."""

    __tablename__ = "chat_messages"

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    chat_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("user_chats.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    role: Mapped[str] = mapped_column(sa.Text, nullable=False)
    content: Mapped[str] = mapped_column(sa.Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )


class Project(Base):
    """Folder that groups chats. Phase 17."""

    __tablename__ = "projects"

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(sa.Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )
    # Phase 18 — project-level context prompt. Applies to every chat
    # inside the project (in addition to the chat's own).
    context_prompt: Mapped[str | None] = mapped_column(
        sa.Text, nullable=True
    )


class ChatInvite(Base):
    """Phase 25 — one-shot invite for a chat or project."""

    __tablename__ = "chat_invites"

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    scope_type: Mapped[str] = mapped_column(sa.Text, nullable=False)
    scope_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True), nullable=False,
    )
    secret: Mapped[str] = mapped_column(
        sa.String(48), nullable=False, unique=True,
    )
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )
    expires_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True,
    )
    redeemed_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True,
    )
    redeemed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )


class ChatMember(Base):
    """Phase 25 — chat membership row."""

    __tablename__ = "chat_members"

    chat_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("user_chats.id", ondelete="CASCADE"),
        primary_key=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    invited_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    joined_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )


class ProjectMember(Base):
    """Phase 25 — project membership row. Members have access to
    every chat inside the project (including chats added later)."""

    __tablename__ = "project_members"

    project_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("projects.id", ondelete="CASCADE"),
        primary_key=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    invited_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    joined_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )


class OnionCallLog(Base):
    """Append-only audit trail for /onionKyc pipeline (Phase 27 C5).

    One row per /onionKyc, /onionKyc_dive, /onionKyc_map invocation
    — regardless of outcome. Powers ``kycai.jobs.onion_audit_summary``
    which posts a daily aggregate to the admin chat.
    """

    __tablename__ = "onion_call_log"

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=True,
    )
    telegram_id: Mapped[int | None] = mapped_column(
        sa.BigInteger, nullable=True
    )
    action: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    query: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    url: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    is_onion_url: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, server_default=text("false")
    )
    hit_count: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    pages_crawled: Mapped[int | None] = mapped_column(
        sa.Integer, nullable=True
    )
    duration_s: Mapped[decimal.Decimal | None] = mapped_column(
        sa.Numeric(8, 2), nullable=True
    )
    blocked_categories: Mapped[list[str]] = mapped_column(
        ARRAY(sa.Text),
        nullable=False,
        server_default=text("'{}'::text[]"),
    )
    status: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    error: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=text("NOW()"),
    )
