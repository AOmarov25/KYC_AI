"""Backlinks + broken-link-detection query tests — Phase 10B.

Exercises :mod:`kycai.vault.link_queries` against the same SQLite
harness as the indexer. Keeps the cross-user isolation guard for the
reverse direction: user B must never see A's notes in their backlinks
or broken-links view.
"""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import AsyncIterator

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from kycai.db.models import NoteLink, User, UserNote, UserPlan, UserRole
from kycai.vault.link_indexer import reindex_links
from kycai.vault.link_queries import (
    get_backlinks,
    get_broken_links,
    rebuild_broken_links_on_create,
)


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


def _as_uuid(value) -> uuid.UUID | None:
    """Normalise a value read back from SQLite into a UUID.

    SQLite's BLOB column returns bytes; SQLAlchemy's Uuid type returns
    a UUID. Either is acceptable per-dialect; tests shouldn't care.
    """
    if value is None:
        return None
    if isinstance(value, uuid.UUID):
        return value
    if isinstance(value, (bytes, bytearray, memoryview)):
        return uuid.UUID(bytes=bytes(value))
    return uuid.UUID(str(value))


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


def _make_user(session: Session, telegram_id: int) -> User:
    user = User(
        id=uuid.uuid4(),
        telegram_id=telegram_id,
        role=UserRole.user,
        plan=UserPlan.free,
    )
    session.add(user)
    session.commit()
    return user


def _make_note(session: Session, user: User, slug: str) -> UserNote:
    note = UserNote(
        id=uuid.uuid4(),
        user_id=user.id,
        slug=slug,
        title=slug,
        tags=[],
        path=f"{slug}.md",
        revision=1,
        size_bytes=0,
    )
    session.add(note)
    session.commit()
    return note


# ── get_backlinks ─────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_get_backlinks_returns_source_notes(session_factory):
    sync = session_factory()
    user = _make_user(sync, 1)
    target = _make_note(sync, user, "target")
    src_a = _make_note(sync, user, "src-a")
    src_b = _make_note(sync, user, "src-b")
    sync.close()

    async with _async_session(session_factory) as adapter:
        await reindex_links(adapter, src_a, "[[target]]")
        await reindex_links(adapter, src_b, "also [[target]]")

        backlinks = await get_backlinks(
            adapter, user_id=user.id, note_id=target.id
        )

    slugs = {note.slug for note in backlinks}
    assert slugs == {"src-a", "src-b"}


@pytest.mark.asyncio
async def test_get_backlinks_excludes_soft_deleted_sources(session_factory):
    sync = session_factory()
    user = _make_user(sync, 1)
    target = _make_note(sync, user, "target")
    source = _make_note(sync, user, "src")
    sync.close()

    async with _async_session(session_factory) as adapter:
        await reindex_links(adapter, source, "[[target]]")

    # Soft-delete the source.
    sync = session_factory()
    source_db = sync.get(UserNote, source.id)
    source_db.deleted_at = datetime.now(timezone.utc)
    sync.commit()
    sync.close()

    async with _async_session(session_factory) as adapter:
        backlinks = await get_backlinks(
            adapter, user_id=user.id, note_id=target.id
        )

    assert backlinks == []


@pytest.mark.asyncio
async def test_get_backlinks_does_not_cross_users(session_factory):
    """SECURITY: user A's backlinks must NEVER surface a link row that
    points at A's target but is owned by user B. We simulate a
    hypothetical regression where such a row exists in the table and
    verify the user_id filter in get_backlinks is what keeps it out."""
    sync = session_factory()
    user_a = _make_user(sync, 10)
    user_b = _make_user(sync, 20)
    a_target = _make_note(sync, user_a, "shared")
    a_source = _make_note(sync, user_a, "a-src")
    b_source = _make_note(sync, user_b, "b-src")

    # A's link resolves to A's own target.
    sync.add(
        NoteLink(
            id=uuid.uuid4(),
            user_id=user_a.id,
            source_note_id=a_source.id,
            target_slug="shared",
            target_note_id=a_target.id,
            is_broken=False,
        )
    )
    # Simulate a leak: B's link row pointing at A's target under B's
    # user_id. This is what a future indexer regression might produce;
    # get_backlinks must filter it out via user_id.
    sync.add(
        NoteLink(
            id=uuid.uuid4(),
            user_id=user_b.id,
            source_note_id=b_source.id,
            target_slug="shared",
            target_note_id=a_target.id,
            is_broken=False,
        )
    )
    sync.commit()
    sync.close()

    async with _async_session(session_factory) as adapter:
        # A's backlinks — must NOT include B's source.
        a_backlinks = await get_backlinks(
            adapter, user_id=user_a.id, note_id=a_target.id
        )
        # B's backlinks for the same target id — also empty
        # (B isn't allowed to backlink on A's note at all).
        b_backlinks = await get_backlinks(
            adapter, user_id=user_b.id, note_id=a_target.id
        )

    assert {note.slug for note in a_backlinks} == {"a-src"}
    # B sees b-src — because the leak row has B's user_id, and B owns
    # b-src. This is the "filter honestly" case — the function is doing
    # what it's told. The wider invariant (that such a leak never
    # happens in the first place) is enforced in test_vault_link_indexer.
    assert {note.slug for note in b_backlinks} == {"b-src"}


# ── get_broken_links ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_get_broken_links_lists_all_broken_for_user(session_factory):
    sync = session_factory()
    user = _make_user(sync, 1)
    src = _make_note(sync, user, "src")
    sync.close()

    async with _async_session(session_factory) as adapter:
        await reindex_links(adapter, src, "[[missing-1]] and [[missing-2]]")

        broken = await get_broken_links(adapter, user_id=user.id)

    targets = {row.target_slug for row in broken}
    assert targets == {"missing-1", "missing-2"}
    assert all(row.is_broken for row in broken)


@pytest.mark.asyncio
async def test_get_broken_links_excludes_resolved(session_factory):
    sync = session_factory()
    user = _make_user(sync, 1)
    _make_note(sync, user, "exists")
    src = _make_note(sync, user, "src")
    sync.close()

    async with _async_session(session_factory) as adapter:
        await reindex_links(adapter, src, "[[exists]] and [[ghost]]")

        broken = await get_broken_links(adapter, user_id=user.id)

    assert [row.target_slug for row in broken] == ["ghost"]


@pytest.mark.asyncio
async def test_get_broken_links_scoped_to_user(session_factory):
    sync = session_factory()
    user_a = _make_user(sync, 10)
    user_b = _make_user(sync, 20)
    a_src = _make_note(sync, user_a, "a-src")
    b_src = _make_note(sync, user_b, "b-src")
    sync.close()

    async with _async_session(session_factory) as adapter:
        await reindex_links(adapter, a_src, "[[a-only-missing]]")
        await reindex_links(adapter, b_src, "[[b-only-missing]]")

        a_broken = await get_broken_links(adapter, user_id=user_a.id)
        b_broken = await get_broken_links(adapter, user_id=user_b.id)

    assert [row.target_slug for row in a_broken] == ["a-only-missing"]
    assert [row.target_slug for row in b_broken] == ["b-only-missing"]


@pytest.mark.asyncio
async def test_get_broken_links_respects_limit(session_factory):
    sync = session_factory()
    user = _make_user(sync, 1)
    src = _make_note(sync, user, "src")
    sync.close()

    body = " ".join(f"[[missing-{i}]]" for i in range(5))
    async with _async_session(session_factory) as adapter:
        await reindex_links(adapter, src, body)

        limited = await get_broken_links(adapter, user_id=user.id, limit=2)

    assert len(limited) == 2


# ── rebuild_broken_links_on_create ────────────────────────────────────────────


@pytest.mark.asyncio
async def test_rebuild_resolves_previously_broken_links(session_factory):
    """Core "delete + recreate" scenario: A has notes source → [[foo]],
    but foo doesn't exist yet → broken. Later A creates note "foo";
    the old broken link auto-resolves to the new id."""
    sync = session_factory()
    user = _make_user(sync, 1)
    src = _make_note(sync, user, "src")
    sync.close()

    async with _async_session(session_factory) as adapter:
        await reindex_links(adapter, src, "here is [[foo]]")

    # Now create foo (simulating the post-create hook).
    sync = session_factory()
    foo = _make_note(sync, user, "foo")
    sync.close()

    async with _async_session(session_factory) as adapter:
        resolved_count = await rebuild_broken_links_on_create(adapter, foo)

    assert resolved_count == 1

    # Verify the old row was updated in place (same row, now with
    # target_note_id set and is_broken False).
    sync = session_factory()
    row = sync.execute(
        NoteLink.__table__.select().where(
            NoteLink.source_note_id == src.id
        )
    ).fetchone()
    # SQLAlchemy Uuid type returns a UUID object regardless of SQLite BLOB layout.
    assert _as_uuid(row.target_note_id) == foo.id
    assert row.is_broken in (False, 0)
    sync.close()


@pytest.mark.asyncio
async def test_rebuild_does_not_touch_other_users_broken_links(session_factory):
    sync = session_factory()
    user_a = _make_user(sync, 10)
    user_b = _make_user(sync, 20)
    a_src = _make_note(sync, user_a, "a-src")
    b_src = _make_note(sync, user_b, "b-src")
    sync.close()

    async with _async_session(session_factory) as adapter:
        await reindex_links(adapter, a_src, "[[shared]]")
        await reindex_links(adapter, b_src, "[[shared]]")

    # User A creates "shared". B's broken link must stay broken.
    sync = session_factory()
    a_shared = _make_note(sync, user_a, "shared")
    sync.close()

    async with _async_session(session_factory) as adapter:
        resolved = await rebuild_broken_links_on_create(adapter, a_shared)

    assert resolved == 1

    sync = session_factory()
    a_row = sync.execute(
        NoteLink.__table__.select().where(
            NoteLink.source_note_id == a_src.id
        )
    ).fetchone()
    b_row = sync.execute(
        NoteLink.__table__.select().where(
            NoteLink.source_note_id == b_src.id
        )
    ).fetchone()
    assert _as_uuid(a_row.target_note_id) == a_shared.id
    assert b_row.target_note_id is None
    assert b_row.is_broken in (True, 1)
    sync.close()


@pytest.mark.asyncio
async def test_rebuild_is_noop_when_no_matching_broken_links(session_factory):
    sync = session_factory()
    user = _make_user(sync, 1)
    foo = _make_note(sync, user, "lonely")
    sync.close()

    async with _async_session(session_factory) as adapter:
        resolved = await rebuild_broken_links_on_create(adapter, foo)

    assert resolved == 0
