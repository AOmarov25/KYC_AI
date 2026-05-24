"""Link indexer unit tests — Phase 10B.

Every test runs against the same SQLite harness the rest of the vault
suite uses (see test_vault_repository.py for the pattern). The
user-isolation test is load-bearing: a crafted ``[[...]]`` in user A's
body MUST NOT resolve to a note owned by user B, or the whole
wikilinks feature is a cross-tenant leak.
"""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import AsyncIterator

import pytest
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from kycai.db.models import NoteLink, User, UserNote, UserPlan, UserRole
from kycai.vault.link_indexer import reindex_links


@compiles(JSONB, "sqlite")
def _sqlite_render_jsonb(type_, compiler, **kw):  # noqa: D401
    return "JSON"


_USERS_DDL = """
CREATE TABLE users (
    id BLOB PRIMARY KEY,
    telegram_id BIGINT UNIQUE,
    role VARCHAR NOT NULL DEFAULT 'user',
    plan VARCHAR NOT NULL DEFAULT 'free',
    is_active BOOLEAN NOT NULL DEFAULT 1,
    created_at DATETIME NOT NULL DEFAULT (NOW()),
    last_seen_at DATETIME NOT NULL DEFAULT (NOW()),
    litellm_virtual_key_id TEXT,
    litellm_team_id TEXT,
    trial_expires_at DATETIME,
    nextcloud_username TEXT UNIQUE,
    nextcloud_password_enc TEXT,
    nextcloud_quota_bytes BIGINT,
    nextcloud_provisioned_at DATETIME
)
"""

_USER_NOTES_DDL = """
CREATE TABLE user_notes (
    id BLOB PRIMARY KEY,
    user_id BLOB NOT NULL,
    slug VARCHAR(160) NOT NULL,
    title VARCHAR(255) NOT NULL,
    tags JSON NOT NULL DEFAULT '[]',
    path TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    created_at DATETIME NOT NULL DEFAULT (NOW()),
    updated_at DATETIME NOT NULL DEFAULT (NOW()),
    deleted_at DATETIME,
    folder VARCHAR(100),
    is_immutable BOOLEAN NOT NULL DEFAULT 0,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
)
"""

_NOTE_LINKS_DDL = """
CREATE TABLE note_links (
    id BLOB PRIMARY KEY,
    user_id BLOB NOT NULL,
    source_note_id BLOB NOT NULL,
    target_slug VARCHAR(160) NOT NULL,
    target_note_id BLOB,
    display_text VARCHAR(255),
    is_broken BOOLEAN NOT NULL DEFAULT 0,
    created_at DATETIME NOT NULL DEFAULT (NOW()),
    FOREIGN KEY (source_note_id) REFERENCES user_notes(id) ON DELETE CASCADE,
    FOREIGN KEY (target_note_id) REFERENCES user_notes(id) ON DELETE SET NULL
)
"""

# Phase 10C — note_revisions mirror (see test_vault_repository for rationale).
_NOTE_REVISIONS_DDL = """
CREATE TABLE note_revisions (
    id BLOB PRIMARY KEY,
    note_id BLOB NOT NULL,
    user_id BLOB NOT NULL,
    revision_num INTEGER NOT NULL,
    title VARCHAR(255) NOT NULL,
    body TEXT NOT NULL,
    tags TEXT NOT NULL DEFAULT '[]',
    folder VARCHAR(100),
    size_bytes INTEGER NOT NULL,
    created_at DATETIME NOT NULL DEFAULT (NOW()),
    FOREIGN KEY (note_id) REFERENCES user_notes(id) ON DELETE CASCADE
)
"""


class _AsyncSessionAdapter:
    def __init__(self, session: Session) -> None:
        self._session = session

    async def execute(self, *args, **kwargs):
        return self._session.execute(*args, **kwargs)

    def add(self, *args, **kwargs) -> None:
        self._session.add(*args, **kwargs)

    def add_all(self, *args, **kwargs) -> None:
        self._session.add_all(*args, **kwargs)

    async def commit(self) -> None:
        self._session.commit()

    async def rollback(self) -> None:
        self._session.rollback()


@pytest.fixture
def sqlite_engine():
    engine = create_engine(
        "sqlite+pysqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _register(dbapi_connection, _conn_record) -> None:
        dbapi_connection.create_function(
            "NOW", 0, lambda: datetime.now(timezone.utc).isoformat()
        )
        dbapi_connection.create_function(
            "gen_random_uuid", 0, lambda: str(uuid.uuid4())
        )

    with engine.begin() as conn:
        conn.execute(text(_USERS_DDL))
        conn.execute(text(_USER_NOTES_DDL))
        conn.execute(text(_NOTE_LINKS_DDL))
        conn.execute(text(_NOTE_REVISIONS_DDL))

    yield engine
    engine.dispose()


@pytest.fixture
def session_factory(sqlite_engine):
    return sessionmaker(bind=sqlite_engine, expire_on_commit=False)


@asynccontextmanager
async def _async_session(session_factory) -> AsyncIterator[_AsyncSessionAdapter]:
    session = session_factory()
    try:
        yield _AsyncSessionAdapter(session)
    finally:
        session.close()


def _make_user(
    session: Session, *, telegram_id: int, plan: UserPlan = UserPlan.free
) -> User:
    user = User(
        id=uuid.uuid4(),
        telegram_id=telegram_id,
        role=UserRole.user,
        plan=plan,
    )
    session.add(user)
    session.commit()
    return user


def _make_note(
    session: Session, *, user: User, slug: str, title: str | None = None
) -> UserNote:
    note = UserNote(
        id=uuid.uuid4(),
        user_id=user.id,
        slug=slug,
        title=title or slug,
        tags=[],
        path=f"{slug}.md",
        revision=1,
        size_bytes=0,
    )
    session.add(note)
    session.commit()
    return note


# ── happy path ────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_reindex_resolves_existing_target(session_factory):
    sync = session_factory()
    user = _make_user(sync, telegram_id=1)
    target = _make_note(sync, user=user, slug="target")
    source = _make_note(sync, user=user, slug="source")
    sync.close()

    async with _async_session(session_factory) as adapter:
        summary = await reindex_links(adapter, source, "refer to [[target]] here.")

    assert summary == {"parsed": 1, "resolved": 1, "broken": 0, "inserted": 1}

    read = session_factory()
    rows = read.execute(
        select(NoteLink).where(NoteLink.source_note_id == source.id)
    ).scalars().all()
    assert len(rows) == 1
    assert rows[0].target_note_id == target.id
    assert rows[0].is_broken is False
    assert rows[0].target_slug == "target"


@pytest.mark.asyncio
async def test_reindex_marks_missing_target_broken(session_factory):
    sync = session_factory()
    user = _make_user(sync, telegram_id=1)
    source = _make_note(sync, user=user, slug="source")
    sync.close()

    async with _async_session(session_factory) as adapter:
        summary = await reindex_links(
            adapter, source, "see [[never-exists]] ok?"
        )

    assert summary["broken"] == 1
    assert summary["resolved"] == 0

    read = session_factory()
    rows = read.execute(
        select(NoteLink).where(NoteLink.source_note_id == source.id)
    ).scalars().all()
    assert len(rows) == 1
    assert rows[0].target_note_id is None
    assert rows[0].is_broken is True


@pytest.mark.asyncio
async def test_reindex_preserves_display_text(session_factory):
    sync = session_factory()
    user = _make_user(sync, telegram_id=1)
    target = _make_note(sync, user=user, slug="arch")
    source = _make_note(sync, user=user, slug="source")
    sync.close()

    async with _async_session(session_factory) as adapter:
        await reindex_links(adapter, source, "[[arch|architecture doc]]")

    read = session_factory()
    row = read.execute(
        select(NoteLink).where(NoteLink.source_note_id == source.id)
    ).scalar_one()
    assert row.display_text == "architecture doc"
    assert row.target_note_id == target.id


@pytest.mark.asyncio
async def test_reindex_dedupes_duplicate_slug_in_body(session_factory):
    sync = session_factory()
    user = _make_user(sync, telegram_id=1)
    target = _make_note(sync, user=user, slug="target")
    source = _make_note(sync, user=user, slug="source")
    sync.close()

    async with _async_session(session_factory) as adapter:
        summary = await reindex_links(
            adapter, source, "[[target]] and again [[target|alias]] once more"
        )

    # Dedupe keeps first occurrence's display (None), drops the alias.
    assert summary["parsed"] == 2
    assert summary["inserted"] == 1

    read = session_factory()
    rows = read.execute(
        select(NoteLink).where(NoteLink.source_note_id == source.id)
    ).scalars().all()
    assert len(rows) == 1
    assert rows[0].display_text is None


# ── re-index replaces old rows ────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_reindex_replaces_prior_links(session_factory):
    sync = session_factory()
    user = _make_user(sync, telegram_id=1)
    old_target = _make_note(sync, user=user, slug="old-target")
    new_target = _make_note(sync, user=user, slug="new-target")
    source = _make_note(sync, user=user, slug="source")
    sync.close()

    async with _async_session(session_factory) as adapter:
        await reindex_links(adapter, source, "[[old-target]]")
        await reindex_links(adapter, source, "[[new-target]]")

    read = session_factory()
    rows = read.execute(
        select(NoteLink).where(NoteLink.source_note_id == source.id)
    ).scalars().all()
    assert len(rows) == 1
    assert rows[0].target_note_id == new_target.id
    assert rows[0].target_slug == "new-target"


@pytest.mark.asyncio
async def test_reindex_empty_body_clears_links(session_factory):
    sync = session_factory()
    user = _make_user(sync, telegram_id=1)
    target = _make_note(sync, user=user, slug="target")
    source = _make_note(sync, user=user, slug="source")
    sync.close()

    async with _async_session(session_factory) as adapter:
        await reindex_links(adapter, source, "[[target]]")
        await reindex_links(adapter, source, "")

    read = session_factory()
    rows = read.execute(
        select(NoteLink).where(NoteLink.source_note_id == source.id)
    ).scalars().all()
    assert rows == []


# ── SECURITY: cross-user isolation (load-bearing) ─────────────────────────────


@pytest.mark.asyncio
async def test_cross_user_link_does_not_resolve(session_factory):
    """A ``[[...]]`` in user A's body MUST NOT resolve to user B's note.

    Both users have a note with slug ``shared``. When user A writes
    ``[[shared]]`` the link must resolve to A's own note (or, if A has
    no such note, mark broken) — never to B's note.
    """
    sync = session_factory()
    user_a = _make_user(sync, telegram_id=10)
    user_b = _make_user(sync, telegram_id=20)

    # Only user B has a note called "shared".
    b_shared = _make_note(sync, user=user_b, slug="shared")
    a_source = _make_note(sync, user=user_a, slug="a-source")
    sync.close()

    async with _async_session(session_factory) as adapter:
        summary = await reindex_links(adapter, a_source, "look at [[shared]]")

    # Must be broken — A has no "shared" even though B does.
    assert summary["broken"] == 1
    assert summary["resolved"] == 0

    read = session_factory()
    row = read.execute(
        select(NoteLink).where(NoteLink.source_note_id == a_source.id)
    ).scalar_one()
    assert row.target_note_id is None, (
        "cross-user leak: A's link resolved to B's note id "
        f"{row.target_note_id} vs B's shared {b_shared.id}"
    )
    assert row.is_broken is True
    assert row.user_id == user_a.id


@pytest.mark.asyncio
async def test_cross_user_backlinks_do_not_leak(session_factory):
    """User A has a ``[[secret]]`` link; user B creates a note titled
    'secret'. A's backlinks query (via user_id filter) must NOT include
    B's note as a target."""
    sync = session_factory()
    user_a = _make_user(sync, telegram_id=10)
    user_b = _make_user(sync, telegram_id=20)

    a_target = _make_note(sync, user=user_a, slug="secret")
    a_source = _make_note(sync, user=user_a, slug="a-source")
    b_source = _make_note(sync, user=user_b, slug="b-source")
    sync.close()

    # A's source points at A's own "secret" — resolves fine.
    async with _async_session(session_factory) as adapter:
        await reindex_links(adapter, a_source, "[[secret]]")

    # B writes the same wikilink — must NOT resolve to A's secret.
    async with _async_session(session_factory) as adapter:
        await reindex_links(adapter, b_source, "[[secret]]")

    read = session_factory()

    # A's link is resolved.
    a_row = read.execute(
        select(NoteLink).where(NoteLink.source_note_id == a_source.id)
    ).scalar_one()
    assert a_row.target_note_id == a_target.id
    assert a_row.is_broken is False

    # B's link is broken — did NOT leak to A's target.
    b_row = read.execute(
        select(NoteLink).where(NoteLink.source_note_id == b_source.id)
    ).scalar_one()
    assert b_row.target_note_id is None
    assert b_row.is_broken is True
    assert b_row.user_id == user_b.id


@pytest.mark.asyncio
async def test_soft_deleted_target_is_not_resolvable(session_factory):
    """A note with deleted_at set must not satisfy a new link."""
    sync = session_factory()
    user = _make_user(sync, telegram_id=1)
    target = _make_note(sync, user=user, slug="target")
    target.deleted_at = datetime.now(timezone.utc)
    sync.add(target)
    sync.commit()
    source = _make_note(sync, user=user, slug="source")
    sync.close()

    async with _async_session(session_factory) as adapter:
        await reindex_links(adapter, source, "[[target]]")

    read = session_factory()
    row = read.execute(
        select(NoteLink).where(NoteLink.source_note_id == source.id)
    ).scalar_one()
    assert row.is_broken is True
    assert row.target_note_id is None
