"""Repository unit tests for the Obsidian vault — Phase 8A.

Uses an in-memory SQLite DB matching the pattern in
tests/test_api_referrals_integration.py. Both user_notes and users live in
the schema so the FK + user isolation invariants can be exercised.
"""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import AsyncIterator

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from kycai.db.models import NoteRevision, User, UserNote, UserPlan, UserRole
from sqlalchemy import select as _select


# Teach SQLite how to render JSONB columns. DDL only — the column still
# behaves as JSON at runtime because SQLAlchemy's JSONB inherits JSON's type
# handling and just overrides the DDL spelling.
@compiles(JSONB, "sqlite")
def _sqlite_render_jsonb(type_, compiler, **kw):
    return "JSON"
from kycai.vault.repository import (
    NoteNotFound,
    RevisionConflict,
    RevisionNotFound,
    VaultFeatureDisabled,
    VaultQuotaExceeded,
    VaultRepository,
)


# ── test harness ──────────────────────────────────────────────────────────────


class _AsyncSessionAdapter:
    """Minimal AsyncSession-shaped wrapper over a sync Session."""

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

    async def refresh(self, *args, **kwargs) -> None:
        self._session.refresh(*args, **kwargs)

    async def rollback(self) -> None:
        self._session.rollback()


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

# Phase 10B — note_links mirror. Partial indexes from the migration are
# PG-only; SQLite just needs the table to exist so the link-indexer's
# DELETE/INSERT runs end-to-end.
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

# Phase 10C — note_revisions mirror. JSONB and partial indexes are PG-only;
# the SQLite shape just needs to accept inserts from snapshot_revision() so
# update_note tests exercise the pre-update snapshot path end-to-end.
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
            "now", 0, lambda: datetime.now(timezone.utc).isoformat()
        )
        dbapi_connection.create_function("gen_random_uuid", 0, lambda: str(uuid.uuid4()))

    # Use raw DDL to avoid PG-specific server-defaults (e.g. `'[]'::jsonb`)
    # that the SQLite parser chokes on. The shape matches migration 0007
    # closely enough for all repository invariants to hold.
    with engine.begin() as conn:
        from sqlalchemy import text as _text

        conn.execute(_text(_USERS_DDL))
        conn.execute(_text(_USER_NOTES_DDL))
        conn.execute(_text(_NOTE_LINKS_DDL))
        conn.execute(_text(_NOTE_REVISIONS_DDL))

    yield engine
    engine.dispose()


@pytest.fixture
def session_factory(sqlite_engine):
    return sessionmaker(bind=sqlite_engine, expire_on_commit=False)


@asynccontextmanager
async def _session(factory) -> AsyncIterator[_AsyncSessionAdapter]:
    sess = factory()
    try:
        yield _AsyncSessionAdapter(sess)
    finally:
        sess.close()


def _make_user(factory, *, plan: str = "free") -> User:
    with factory() as s:
        u = User(
            id=uuid.uuid4(),
            telegram_id=int(str(uuid.uuid4().int)[:10]),
            role=UserRole.user,
            plan=UserPlan[plan] if plan in UserPlan.__members__ else UserPlan.free,
            is_active=True,
            created_at=datetime.now(timezone.utc),
            last_seen_at=datetime.now(timezone.utc),
        )
        s.add(u)
        s.commit()
        s.refresh(u)
        return u


@pytest.fixture
def vault_root(tmp_path) -> Path:
    return tmp_path / "workspace"


# ── create ────────────────────────────────────────────────────────────────────


async def test_create_note_basic(session_factory, vault_root):
    user = _make_user(session_factory)
    tg_id = 10001
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        note = await repo.create_note(
            user_id=user.id,
            telegram_id=tg_id,
            title="My First Note",
            body="# Hello\n\nBody here.",
            tags=["alpha"],
            plan="free",
        )
    assert note.slug == "my-first-note"
    assert note.revision == 1
    assert note.tags == ["alpha"]
    file_path = vault_root / str(tg_id) / "vault" / "my-first-note.md"
    assert file_path.exists()
    assert "Hello" in file_path.read_text()


async def test_create_note_cyrillic_title_transliterated(session_factory, vault_root):
    # Phase 9 slug-fix: Russian titles transliterate to Latin instead of raising.
    user = _make_user(session_factory)
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        note = await repo.create_note(
            user_id=user.id,
            telegram_id=10002,
            title="Привет",
            body="body",
            tags=None,
            plan="free",
        )
    assert note.slug == "privet"
    assert note.title == "Привет"


# ── tier enforcement ──────────────────────────────────────────────────────────


async def test_create_note_fails_when_notes_limit_hit(
    session_factory, vault_root, monkeypatch
):
    """free plan → cap at 50; patch to 2 for a compact test."""
    import kycai.config.plans as plans

    monkeypatch.setitem(plans.PLANS["free"]["vault"], "max_notes", 2)

    user = _make_user(session_factory)
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        await repo.create_note(
            user_id=user.id,
            telegram_id=10003,
            title="One",
            body="b",
            tags=None,
            plan="free",
        )
        await repo.create_note(
            user_id=user.id,
            telegram_id=10003,
            title="Two",
            body="b",
            tags=None,
            plan="free",
        )
        with pytest.raises(VaultQuotaExceeded) as excinfo:
            await repo.create_note(
                user_id=user.id,
                telegram_id=10003,
                title="Three",
                body="b",
                tags=None,
                plan="free",
            )
        assert excinfo.value.limit_type == "max_notes"


async def test_create_note_fails_when_size_exceeds_tier(session_factory, vault_root):
    user = _make_user(session_factory)
    # free plan = 64 KB per note.
    huge = "x" * (64 * 1024 + 10)
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        with pytest.raises(VaultQuotaExceeded) as excinfo:
            await repo.create_note(
                user_id=user.id,
                telegram_id=10004,
                title="Big",
                body=huge,
                tags=None,
                plan="free",
            )
        assert excinfo.value.limit_type == "note_size_bytes"


async def test_create_note_fails_for_plan_without_crud(session_factory, vault_root, monkeypatch):
    import kycai.config.plans as plans

    monkeypatch.setitem(plans.PLANS["free"]["vault"], "crud", False)

    user = _make_user(session_factory)
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        with pytest.raises(VaultFeatureDisabled):
            await repo.create_note(
                user_id=user.id,
                telegram_id=10005,
                title="nope",
                body="b",
                tags=None,
                plan="free",
            )


# ── read / list ───────────────────────────────────────────────────────────────


async def test_list_notes_and_isolation(session_factory, vault_root):
    user_a = _make_user(session_factory)
    user_b = _make_user(session_factory)

    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        await repo.create_note(
            user_id=user_a.id,
            telegram_id=11001,
            title="A-one",
            body="a",
            tags=None,
            plan="free",
        )
        await repo.create_note(
            user_id=user_a.id,
            telegram_id=11001,
            title="A-two",
            body="a",
            tags=None,
            plan="free",
        )
        await repo.create_note(
            user_id=user_b.id,
            telegram_id=11002,
            title="B-one",
            body="b",
            tags=None,
            plan="free",
        )

        a_notes, a_total = await repo.list_notes(user_a.id)
        b_notes, b_total = await repo.list_notes(user_b.id)
        assert a_total == 2
        assert b_total == 1
        assert {n.title for n in a_notes} == {"A-one", "A-two"}
        assert {n.title for n in b_notes} == {"B-one"}


async def test_get_note_by_slug_or_id_cross_user_denied(session_factory, vault_root):
    user_a = _make_user(session_factory)
    user_b = _make_user(session_factory)

    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        note = await repo.create_note(
            user_id=user_a.id,
            telegram_id=12001,
            title="A-secret",
            body="a",
            tags=None,
            plan="free",
        )

        # user B trying to read user A's note by slug → NoteNotFound
        with pytest.raises(NoteNotFound):
            await repo.get_note_by_slug_or_id(user_b.id, note.slug)

        # …by id → also NoteNotFound
        with pytest.raises(NoteNotFound):
            await repo.get_note_by_slug_or_id(user_b.id, str(note.id))


# ── update / optimistic locking ───────────────────────────────────────────────


async def test_update_note_happy_path(session_factory, vault_root):
    user = _make_user(session_factory)
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        note = await repo.create_note(
            user_id=user.id,
            telegram_id=13001,
            title="Edit me",
            body="v1",
            tags=None,
            plan="free",
        )
        updated = await repo.update_note(
            user_id=user.id,
            telegram_id=13001,
            identifier=note.slug,
            new_body="v2",
            expected_revision=1,
            plan="free",
        )
        assert updated.revision == 2
        file_path = vault_root / "13001" / "vault" / f"{note.slug}.md"
        assert "v2" in file_path.read_text()


async def test_update_note_stale_revision_raises(session_factory, vault_root):
    user = _make_user(session_factory)
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        note = await repo.create_note(
            user_id=user.id,
            telegram_id=13002,
            title="Race",
            body="v1",
            tags=None,
            plan="free",
        )
        await repo.update_note(
            user_id=user.id,
            telegram_id=13002,
            identifier=note.slug,
            new_body="v2",
            expected_revision=1,
            plan="free",
        )
        # Second writer still thinks revision is 1 — must conflict.
        with pytest.raises(RevisionConflict) as excinfo:
            await repo.update_note(
                user_id=user.id,
                telegram_id=13002,
                identifier=note.slug,
                new_body="v3",
                expected_revision=1,
                plan="free",
            )
        assert excinfo.value.expected == 1
        assert excinfo.value.actual == 2


# ── delete ────────────────────────────────────────────────────────────────────


async def test_delete_note_soft_removes_from_listings(session_factory, vault_root):
    user = _make_user(session_factory)
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        note = await repo.create_note(
            user_id=user.id,
            telegram_id=14001,
            title="To delete",
            body="b",
            tags=None,
            plan="free",
        )
        await repo.delete_note(user.id, 14001, note.slug)

        notes, total = await repo.list_notes(user.id)
        assert total == 0
        assert notes == []

        # Still invisible via direct lookup.
        with pytest.raises(NoteNotFound):
            await repo.get_note_by_slug_or_id(user.id, note.slug)


# ── rename / tags / search ────────────────────────────────────────────────────


async def test_rename_note_moves_file_and_updates_slug(session_factory, vault_root):
    user = _make_user(session_factory)
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        note = await repo.create_note(
            user_id=user.id,
            telegram_id=15001,
            title="Old Title",
            body="b",
            tags=None,
            plan="free",
        )
        old_slug = note.slug
        renamed = await repo.rename_note(
            user_id=user.id,
            telegram_id=15001,
            identifier=note.slug,
            new_title="New Title",
            plan="free",
        )
        assert renamed.slug == "new-title"
        assert renamed.title == "New Title"
        assert renamed.revision == 2

        base = vault_root / "15001" / "vault"
        assert (base / "new-title.md").exists()
        assert not (base / f"{old_slug}.md").exists()


async def test_set_tags_replaces_tags_and_bumps_revision(session_factory, vault_root):
    user = _make_user(session_factory)
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        note = await repo.create_note(
            user_id=user.id,
            telegram_id=15002,
            title="Tag me",
            body="b",
            tags=["a"],
            plan="free",
        )
        updated = await repo.set_tags(
            user_id=user.id,
            telegram_id=15002,
            identifier=note.slug,
            tags=["a", "b", "c"],
            plan="free",
        )
        assert updated.tags == ["a", "b", "c"]
        assert updated.revision == 2


async def test_search_keyword_finds_by_title(session_factory, vault_root):
    user = _make_user(session_factory)
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        await repo.create_note(
            user_id=user.id,
            telegram_id=16001,
            title="Project Alpha Notes",
            body="body one",
            tags=None,
            plan="free",
        )
        await repo.create_note(
            user_id=user.id,
            telegram_id=16001,
            title="Bravo Kickoff",
            body="body two",
            tags=None,
            plan="free",
        )
        hits = await repo.search_keyword(user.id, 16001, "Alpha")
        assert len(hits) == 1
        note, snippet = hits[0]
        assert note.title == "Project Alpha Notes"
        assert "body one" in snippet


async def test_search_keyword_empty_query_returns_empty(session_factory, vault_root):
    user = _make_user(session_factory)
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        assert await repo.search_keyword(user.id, 99999, "") == []


# ── Phase 10A — folder operations ────────────────────────────────────────────


async def test_create_note_with_folder(session_factory, vault_root):
    user = _make_user(session_factory)
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        note = await repo.create_note(
            user_id=user.id,
            telegram_id=20001,
            title="Folder Note",
            body="body",
            tags=None,
            plan="free",
            folder="work",
        )
    assert note.folder == "work"


async def test_create_note_default_folder_none(session_factory, vault_root):
    """Existing call sites that omit folder still work (folder = NULL)."""
    user = _make_user(session_factory)
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        note = await repo.create_note(
            user_id=user.id,
            telegram_id=20002,
            title="Inbox Note",
            body="body",
            tags=None,
            plan="free",
        )
    assert note.folder is None


async def test_move_to_folder_changes_folder_and_bumps_updated_at(
    session_factory, vault_root
):
    user = _make_user(session_factory)
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        note = await repo.create_note(
            user_id=user.id,
            telegram_id=20003,
            title="Mover",
            body="body",
            tags=None,
            plan="free",
        )
        before_update = note.updated_at

    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        moved = await repo.move_to_folder(user.id, note.slug, "personal")
    assert moved.folder == "personal"
    assert moved.updated_at >= before_update


async def test_move_to_folder_back_to_inbox(session_factory, vault_root):
    user = _make_user(session_factory)
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        note = await repo.create_note(
            user_id=user.id,
            telegram_id=20004,
            title="Back To Inbox",
            body="body",
            tags=None,
            plan="free",
            folder="work",
        )
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        moved = await repo.move_to_folder(user.id, note.slug, None)
    assert moved.folder is None


async def test_move_to_folder_cross_user_denied(session_factory, vault_root):
    """User B cannot move user A's note even via slug."""
    a = _make_user(session_factory)
    b = _make_user(session_factory)
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        note = await repo.create_note(
            user_id=a.id,
            telegram_id=20005,
            title="Cross",
            body="body",
            tags=None,
            plan="free",
        )
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        with pytest.raises(NoteNotFound):
            await repo.move_to_folder(b.id, note.slug, "work")


async def test_list_notes_filter_by_folder_named(session_factory, vault_root):
    user = _make_user(session_factory)
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        await repo.create_note(
            user_id=user.id, telegram_id=20006, title="W One", body="b",
            tags=None, plan="free", folder="work",
        )
        await repo.create_note(
            user_id=user.id, telegram_id=20006, title="W Two", body="b",
            tags=None, plan="free", folder="work",
        )
        await repo.create_note(
            user_id=user.id, telegram_id=20006, title="P One", body="b",
            tags=None, plan="free", folder="personal",
        )
        await repo.create_note(
            user_id=user.id, telegram_id=20006, title="In One", body="b",
            tags=None, plan="free",
        )

    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        work, total_work = await repo.list_notes(user.id, folder="work")
    assert total_work == 2
    assert {n.folder for n in work} == {"work"}


async def test_list_notes_filter_inbox_only(session_factory, vault_root):
    user = _make_user(session_factory)
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        await repo.create_note(
            user_id=user.id, telegram_id=20007, title="W", body="b",
            tags=None, plan="free", folder="work",
        )
        await repo.create_note(
            user_id=user.id, telegram_id=20007, title="In", body="b",
            tags=None, plan="free",
        )

    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        inbox, total_inbox = await repo.list_notes(user.id, folder=None)
    assert total_inbox == 1
    assert inbox[0].folder is None


async def test_list_notes_default_returns_all_folders(session_factory, vault_root):
    """No folder kwarg = legacy behaviour, mixed folders included."""
    user = _make_user(session_factory)
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        await repo.create_note(
            user_id=user.id, telegram_id=20008, title="W", body="b",
            tags=None, plan="free", folder="work",
        )
        await repo.create_note(
            user_id=user.id, telegram_id=20008, title="In", body="b",
            tags=None, plan="free",
        )

    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        notes, total = await repo.list_notes(user.id)
    assert total == 2


# ── Phase 10C: revision snapshot + pruning ────────────────────────────────────


async def test_update_note_creates_pre_update_revision(
    session_factory, vault_root
):
    """update_note must snapshot the old body into note_revisions."""
    user = _make_user(session_factory)
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        note = await repo.create_note(
            user_id=user.id,
            telegram_id=30001,
            title="Rev test",
            body="v1-content",
            tags=None,
            plan="free",
        )
        await repo.update_note(
            user_id=user.id,
            telegram_id=30001,
            identifier=note.slug,
            new_body="v2-content",
            expected_revision=1,
            plan="free",
        )

    # One revision row with the OLD body at revision_num=1.
    sess = session_factory()
    try:
        revs = sess.execute(
            _select(NoteRevision).where(NoteRevision.note_id == note.id)
        ).scalars().all()
        assert len(revs) == 1
        assert revs[0].revision_num == 1
        # NoteContent.to_markdown writes bodies with a trailing newline; the
        # snapshot captures what is on disk, so we compare after strip().
        assert revs[0].body.strip() == "v1-content"
        assert revs[0].user_id == user.id
    finally:
        sess.close()


async def test_update_note_prunes_to_free_tier_cap_of_5(
    session_factory, vault_root
):
    """Free tier keeps only the last 5 revisions — oldest pruned first."""
    user = _make_user(session_factory)
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        note = await repo.create_note(
            user_id=user.id,
            telegram_id=30002,
            title="Prune me",
            body="v1",
            tags=None,
            plan="free",
        )
        # 7 updates → 7 snapshots pre-prune, pruned down to 5.
        for i in range(2, 9):
            await repo.update_note(
                user_id=user.id,
                telegram_id=30002,
                identifier=note.slug,
                new_body=f"v{i}",
                expected_revision=i - 1,
                plan="free",
            )

    sess = session_factory()
    try:
        revs = sess.execute(
            _select(NoteRevision)
            .where(NoteRevision.note_id == note.id)
            .order_by(NoteRevision.revision_num.asc())
        ).scalars().all()
        assert len(revs) == 5, "free tier keeps last 5 revisions only"
        # Oldest kept revision must be the 3rd snapshot (rev_num=3) —
        # snapshots 1 and 2 were pruned.
        assert [r.revision_num for r in revs] == [3, 4, 5, 6, 7]
    finally:
        sess.close()


async def test_enterprise_tier_never_prunes_revisions(
    session_factory, vault_root
):
    """revisions_limit=-1 means unlimited; nothing is pruned."""
    user = _make_user(session_factory)
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        note = await repo.create_note(
            user_id=user.id,
            telegram_id=30003,
            title="Ent",
            body="v1",
            tags=None,
            plan="enterprise",
        )
        for i in range(2, 9):
            await repo.update_note(
                user_id=user.id,
                telegram_id=30003,
                identifier=note.slug,
                new_body=f"v{i}",
                expected_revision=i - 1,
                plan="enterprise",
            )

    sess = session_factory()
    try:
        revs = sess.execute(
            _select(NoteRevision).where(NoteRevision.note_id == note.id)
        ).scalars().all()
        assert len(revs) == 7, "enterprise tier keeps all revisions"
    finally:
        sess.close()


# ── Phase 10C: retrieval + rollback ───────────────────────────────────────────


async def test_list_revisions_returns_newest_first(
    session_factory, vault_root
):
    user = _make_user(session_factory)
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        note = await repo.create_note(
            user_id=user.id, telegram_id=40001, title="H", body="v1",
            tags=None, plan="free",
        )
        for i in range(2, 5):
            await repo.update_note(
                user_id=user.id, telegram_id=40001, identifier=note.slug,
                new_body=f"v{i}", expected_revision=i - 1, plan="free",
            )

    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        got_note, revs = await repo.list_revisions(user.id, note.slug)
    assert got_note.id == note.id
    # 3 snapshots (rev 1, 2, 3), newest-first.
    assert [r.revision_num for r in revs] == [3, 2, 1]


async def test_list_revisions_cross_user_returns_empty(
    session_factory, vault_root
):
    """User A listing User B's note id must not see B's history."""
    user_a = _make_user(session_factory)
    user_b = _make_user(session_factory)
    assert user_a.id != user_b.id

    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        note_b = await repo.create_note(
            user_id=user_b.id, telegram_id=40002, title="B", body="v1",
            tags=None, plan="free",
        )
        await repo.update_note(
            user_id=user_b.id, telegram_id=40002, identifier=note_b.slug,
            new_body="v2", expected_revision=1, plan="free",
        )

    # User A asks for user B's note identifier → get_note_by_slug_or_id
    # raises NoteNotFound before we even reach the history query.
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        with pytest.raises(NoteNotFound):
            await repo.list_revisions(user_a.id, note_b.slug)


async def test_get_revision_snapshot_raises_on_missing(
    session_factory, vault_root
):
    user = _make_user(session_factory)
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        note = await repo.create_note(
            user_id=user.id, telegram_id=40003, title="M", body="v1",
            tags=None, plan="free",
        )
        await repo.update_note(
            user_id=user.id, telegram_id=40003, identifier=note.slug,
            new_body="v2", expected_revision=1, plan="free",
        )

    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        with pytest.raises(RevisionNotFound):
            await repo.get_revision_snapshot(user.id, note.slug, 999)


async def test_rollback_restores_body_and_snapshots_current(
    session_factory, vault_root
):
    user = _make_user(session_factory)
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        note = await repo.create_note(
            user_id=user.id, telegram_id=40004, title="R", body="v1-body",
            tags=None, plan="free",
        )
        for i in range(2, 5):
            await repo.update_note(
                user_id=user.id, telegram_id=40004, identifier=note.slug,
                new_body=f"v{i}-body", expected_revision=i - 1, plan="free",
            )
        # Snapshots present: rev=1,2,3. Current body: v4. Rollback to rev=1.
        rolled = await repo.rollback_to_revision(
            user_id=user.id, telegram_id=40004, identifier=note.slug,
            revision_num=1, plan="free",
        )

    # Note body is now v1 (on disk).
    vault_file = vault_root / "40004" / "vault" / f"{note.slug}.md"
    assert "v1-body" in vault_file.read_text()
    # Revision bumped; rolled.revision is the new head.
    assert rolled.revision == 5

    # Pre-rollback body (v4) was snapshotted as the new rev=4 row.
    sess = session_factory()
    try:
        all_revs = sess.execute(
            _select(NoteRevision)
            .where(NoteRevision.note_id == note.id)
            .order_by(NoteRevision.revision_num.asc())
        ).scalars().all()
        nums = [r.revision_num for r in all_revs]
        assert 4 in nums, "pre-rollback body must be snapshotted"
        rev4 = next(r for r in all_revs if r.revision_num == 4)
        assert rev4.body.strip() == "v4-body"
    finally:
        sess.close()


async def test_rollback_rejects_other_users_revision(
    session_factory, vault_root
):
    """User A must not be able to rollback User B's note."""
    user_a = _make_user(session_factory)
    user_b = _make_user(session_factory)

    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        note_b = await repo.create_note(
            user_id=user_b.id, telegram_id=40005, title="B", body="v1",
            tags=None, plan="free",
        )
        await repo.update_note(
            user_id=user_b.id, telegram_id=40005, identifier=note_b.slug,
            new_body="v2", expected_revision=1, plan="free",
        )

    # User A tries to rollback B's note → collapses to NoteNotFound because
    # get_note_by_slug_or_id filters by user_id before we ever reach the
    # revision query. Covers the security invariant end-to-end.
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        with pytest.raises(NoteNotFound):
            await repo.rollback_to_revision(
                user_id=user_a.id, telegram_id=40005,
                identifier=note_b.slug, revision_num=1, plan="free",
            )
