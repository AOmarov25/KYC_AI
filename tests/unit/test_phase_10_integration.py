"""Phase 10 cross-feature integration tests.

Exercises the three user-facing features added in Phase 10 together:

* **10A Folders** — `user_notes.folder` + `move_to_folder`.
* **10B Wikilinks** — `note_links` + `reindex_links` fired on every write.
* **10C Revisions** — `note_revisions` snapshot on every update + tier-bounded
  prune + rollback.

The goal is not to re-test each feature in isolation (those live in their
own files) but to catch coupling bugs — e.g. does a rollback invalidate
the wikilink index? Does moving a folder break revision snapshots? Does
a cross-user attack leak through any surface when two features are
combined?

Fixture mirrors ``test_vault_repository.py`` with the three Phase 10
tables present in the SQLite in-memory DB.
"""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import AsyncIterator

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from kycai.db.models import NoteLink, NoteRevision, User, UserNote, UserPlan, UserRole
from kycai.vault.repository import (
    NoteNotFound,
    RevisionNotFound,
    VaultRepository,
)


@compiles(JSONB, "sqlite")
def _sqlite_render_jsonb(type_, compiler, **kw):  # noqa: ARG001
    return "JSON"


# ── test harness (copied from test_vault_repository.py) ───────────────────────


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
    def _register(dbapi_connection, _conn_record) -> None:  # noqa: ARG001
        dbapi_connection.create_function(
            "NOW", 0, lambda: datetime.now(timezone.utc).isoformat()
        )
        dbapi_connection.create_function(
            "now", 0, lambda: datetime.now(timezone.utc).isoformat()
        )
        dbapi_connection.create_function(
            "gen_random_uuid", 0, lambda: str(uuid.uuid4())
        )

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


# ── 10A + 10B: folders interoperate with wikilinks ────────────────────────────


async def test_note_in_folder_with_wikilink_resolves(
    session_factory, vault_root
):
    """A note placed in a folder can still be a wikilink target."""
    user = _make_user(session_factory)
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        target = await repo.create_note(
            user_id=user.id, telegram_id=50001, title="Target",
            body="I live in work folder.", tags=None, plan="pro",
            folder="work",
        )
        target_id = target.id
        source = await repo.create_note(
            user_id=user.id, telegram_id=50001, title="Source",
            body="see [[target]] over there", tags=None, plan="pro",
            folder="personal",
        )
        source_id = source.id

    sess = session_factory()
    try:
        link = sess.execute(
            select(NoteLink).where(NoteLink.source_note_id == source_id)
        ).scalar_one()
        assert link.target_note_id == target_id
        assert link.is_broken is False
    finally:
        sess.close()


async def test_move_to_folder_preserves_wikilinks(
    session_factory, vault_root
):
    """Moving a link TARGET between folders must not break incoming links."""
    user = _make_user(session_factory)
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        target = await repo.create_note(
            user_id=user.id, telegram_id=50002, title="Target",
            body="", tags=None, plan="pro", folder="work",
        )
        source = await repo.create_note(
            user_id=user.id, telegram_id=50002, title="Source",
            body="see [[target]]", tags=None, plan="pro",
        )
        # Move target to a different folder. The link resolved on create.
        await repo.move_to_folder(user.id, target.slug, "personal")

    # Link must still point at the same target (folder move is a metadata
    # edit that does NOT reindex links — but it must not invalidate them
    # either).
    sess = session_factory()
    try:
        link = sess.execute(
            select(NoteLink).where(NoteLink.source_note_id == source.id)
        ).scalar_one()
        assert link.target_note_id == target.id
        assert link.is_broken is False
    finally:
        sess.close()


# ── 10A + 10C: folders + revisions ────────────────────────────────────────────


async def test_revision_captures_folder_at_snapshot_time(
    session_factory, vault_root
):
    """Pre-update folder value is preserved in the revision row."""
    user = _make_user(session_factory)
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        note = await repo.create_note(
            user_id=user.id, telegram_id=50003, title="Folder revs",
            body="v1", tags=None, plan="pro", folder="work",
        )
        # Update 1: still in "work" folder.
        await repo.update_note(
            user_id=user.id, telegram_id=50003, identifier=note.slug,
            new_body="v2", expected_revision=1, plan="pro",
        )
        # Now move it to personal.
        await repo.move_to_folder(user.id, note.slug, "personal")
        # Update 2: now in "personal" folder.
        await repo.update_note(
            user_id=user.id, telegram_id=50003, identifier=note.slug,
            new_body="v3", expected_revision=2, plan="pro",
        )

    sess = session_factory()
    try:
        revs = sess.execute(
            select(NoteRevision)
            .where(NoteRevision.note_id == note.id)
            .order_by(NoteRevision.revision_num.asc())
        ).scalars().all()
        # Two snapshots: rev=1 captured while in 'work', rev=2 while in
        # 'personal' (after the folder move).
        assert len(revs) == 2
        assert revs[0].revision_num == 1
        assert revs[0].folder == "work"
        assert revs[1].revision_num == 2
        assert revs[1].folder == "personal"
    finally:
        sess.close()


# ── 10B + 10C: wikilinks + revisions ──────────────────────────────────────────


async def test_revision_captures_wikilink_text_in_body(
    session_factory, vault_root
):
    """Pre-edit body — including [[wikilink]] syntax — survives in the snapshot."""
    user = _make_user(session_factory)
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        await repo.create_note(
            user_id=user.id, telegram_id=50004, title="Target",
            body="", tags=None, plan="pro",
        )
        source = await repo.create_note(
            user_id=user.id, telegram_id=50004, title="Source",
            body="edit with [[target]] here", tags=None, plan="pro",
        )
        # Remove the wikilink in the next edit.
        await repo.update_note(
            user_id=user.id, telegram_id=50004, identifier=source.slug,
            new_body="no link anymore", expected_revision=1, plan="pro",
        )

    sess = session_factory()
    try:
        revs = sess.execute(
            select(NoteRevision).where(NoteRevision.note_id == source.id)
        ).scalars().all()
        assert len(revs) == 1
        # The `[[target]]` syntax must be preserved verbatim in the body
        # snapshot — history is textual, not resolved.
        assert "[[target]]" in revs[0].body
    finally:
        sess.close()


async def test_rollback_reindexes_wikilinks_from_restored_body(
    session_factory, vault_root
):
    """After rollback the note_links table must reflect the restored body.

    Rollback routes through update_note so the link indexer re-fires
    against the restored body — any wikilinks the historical revision
    contained are re-resolved, and wikilinks that were added after the
    historical revision disappear.
    """
    user = _make_user(session_factory)
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        # Create targets.
        await repo.create_note(
            user_id=user.id, telegram_id=50005, title="Alpha",
            body="", tags=None, plan="pro",
        )
        await repo.create_note(
            user_id=user.id, telegram_id=50005, title="Beta",
            body="", tags=None, plan="pro",
        )
        source = await repo.create_note(
            user_id=user.id, telegram_id=50005, title="Source",
            body="start with [[alpha]]", tags=None, plan="pro",
        )
        # Edit: swap the link target.
        await repo.update_note(
            user_id=user.id, telegram_id=50005, identifier=source.slug,
            new_body="now points at [[beta]]", expected_revision=1,
            plan="pro",
        )
        # Now rollback to rev=1 → body is "start with [[alpha]]".
        await repo.rollback_to_revision(
            user_id=user.id, telegram_id=50005, identifier=source.slug,
            revision_num=1, plan="pro",
        )

    sess = session_factory()
    try:
        links = sess.execute(
            select(NoteLink).where(NoteLink.source_note_id == source.id)
        ).scalars().all()
        # Post-rollback the only outgoing link should target "alpha"
        # again — the "beta" link from the intermediate edit is gone.
        assert len(links) == 1
        assert links[0].target_slug == "alpha"
        assert links[0].is_broken is False
    finally:
        sess.close()


# ── 10A + 10B + 10C: all three features in one flow ───────────────────────────


async def test_full_flow_folder_wikilink_revision_rollback(
    session_factory, vault_root
):
    """One note: folder set → wikilink added → edited → folder moved → rolled back."""
    user = _make_user(session_factory)
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        await repo.create_note(
            user_id=user.id, telegram_id=50006, title="Hub",
            body="", tags=None, plan="pro",
        )
        note = await repo.create_note(
            user_id=user.id, telegram_id=50006, title="Notes page",
            body="see [[hub]] for context",
            tags=None, plan="pro", folder="work",
        )
        # Edit + folder move + edit again.
        await repo.update_note(
            user_id=user.id, telegram_id=50006, identifier=note.slug,
            new_body="updated, still mentions [[hub]] though",
            expected_revision=1, plan="pro",
        )
        await repo.move_to_folder(user.id, note.slug, "archive")
        await repo.update_note(
            user_id=user.id, telegram_id=50006, identifier=note.slug,
            new_body="no wikilinks in this version",
            expected_revision=2, plan="pro",
        )
        # Rollback to revision 1 (the ORIGINAL creation body).
        rolled = await repo.rollback_to_revision(
            user_id=user.id, telegram_id=50006, identifier=note.slug,
            revision_num=1, plan="pro",
        )

    # After rollback: revision bumped, folder stays 'archive' (rollback
    # only restores body — folder is a separate /note folder concern).
    assert rolled.revision == 4
    assert rolled.folder == "archive"

    sess = session_factory()
    try:
        # Wikilink re-resolved from the restored body.
        links = sess.execute(
            select(NoteLink).where(NoteLink.source_note_id == note.id)
        ).scalars().all()
        assert len(links) == 1
        assert links[0].target_slug == "hub"
        # Revision history: 3 snapshots (pre-edit-1, pre-edit-2, pre-rollback).
        revs = sess.execute(
            select(NoteRevision)
            .where(NoteRevision.note_id == note.id)
            .order_by(NoteRevision.revision_num.asc())
        ).scalars().all()
        assert [r.revision_num for r in revs] == [1, 2, 3]
    finally:
        sess.close()


# ── tier cap enforcement end-to-end ───────────────────────────────────────────


async def test_free_tier_pruning_through_cross_feature_workload(
    session_factory, vault_root
):
    """Free tier cap=5 still enforced when edits also touch folders + links."""
    user = _make_user(session_factory)
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        await repo.create_note(
            user_id=user.id, telegram_id=50007, title="Target",
            body="", tags=None, plan="free",
        )
        note = await repo.create_note(
            user_id=user.id, telegram_id=50007, title="Worker",
            body="v1 [[target]]", tags=None, plan="free", folder="work",
        )
        # 7 updates, each with a slightly different body. Same note,
        # cap=5 must still hold after the mixed-feature traffic.
        for i in range(2, 9):
            await repo.update_note(
                user_id=user.id, telegram_id=50007, identifier=note.slug,
                new_body=f"v{i} [[target]]", expected_revision=i - 1,
                plan="free",
            )

    sess = session_factory()
    try:
        revs = sess.execute(
            select(NoteRevision).where(NoteRevision.note_id == note.id)
        ).scalars().all()
        assert len(revs) == 5
    finally:
        sess.close()


# ── cross-user isolation spanning all three features ─────────────────────────


async def test_cross_user_cannot_read_folder_linked_note_history(
    session_factory, vault_root
):
    """User A must not reach B's note/links/history through any surface.

    Covers the worst-case leak vector: B owns a note in a private folder
    that is a link target AND has revision history. A must see none of
    it when probing with B's slug.
    """
    user_a = _make_user(session_factory, plan="pro")
    user_b = _make_user(session_factory, plan="pro")

    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        # Setup B's world: target + source with link + history.
        target_b = await repo.create_note(
            user_id=user_b.id, telegram_id=50008, title="PrivTarget",
            body="secret", tags=None, plan="pro", folder="secret",
        )
        target_b_id = target_b.id
        source_b = await repo.create_note(
            user_id=user_b.id, telegram_id=50008, title="PrivSource",
            body="points at [[privtarget]]", tags=None, plan="pro",
            folder="secret",
        )
        source_b_id = source_b.id
        source_b_slug = source_b.slug
        await repo.update_note(
            user_id=user_b.id, telegram_id=50008, identifier=source_b_slug,
            new_body="still [[privtarget]]", expected_revision=1,
            plan="pro",
        )

    # A tries: list_notes scoped to folder, list_revisions, rollback, move.
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        # A's folder listing sees NOTHING in "secret" (it isn't A's folder).
        notes_a, total_a = await repo.list_notes(
            user_a.id, folder="secret"
        )
        assert total_a == 0
        assert notes_a == []

        # A's attempt at B's note history → NoteNotFound.
        with pytest.raises(NoteNotFound):
            await repo.list_revisions(user_a.id, source_b_slug)

        # A's rollback on B's note → NoteNotFound (before revision lookup).
        with pytest.raises(NoteNotFound):
            await repo.rollback_to_revision(
                user_id=user_a.id, telegram_id=50009,
                identifier=source_b_slug, revision_num=1, plan="pro",
            )

        # A's folder-move on B's note → NoteNotFound.
        with pytest.raises(NoteNotFound):
            await repo.move_to_folder(user_a.id, source_b_slug, "work")

    # B's world must be untouched after A's probes.
    sess = session_factory()
    try:
        links_b = sess.execute(
            select(NoteLink).where(NoteLink.source_note_id == source_b_id)
        ).scalars().all()
        assert len(links_b) == 1
        assert links_b[0].target_note_id == target_b_id

        revs_b = sess.execute(
            select(NoteRevision).where(NoteRevision.note_id == source_b_id)
        ).scalars().all()
        assert len(revs_b) == 1  # one snapshot from B's update
    finally:
        sess.close()


async def test_rollback_with_broken_link_rebuilds_correctly(
    session_factory, vault_root
):
    """Rollback body contains a link to a target that was deleted after.

    Edge case: user creates note → adds [[foo]] → deletes foo → rolls
    back to the "added [[foo]]" revision. The link should come back
    marked broken (since foo no longer exists).
    """
    user = _make_user(session_factory)
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        foo = await repo.create_note(
            user_id=user.id, telegram_id=50010, title="Foo",
            body="", tags=None, plan="pro",
        )
        source = await repo.create_note(
            user_id=user.id, telegram_id=50010, title="Source",
            body="mentions [[foo]]", tags=None, plan="pro",
        )
        # Drop the link.
        await repo.update_note(
            user_id=user.id, telegram_id=50010, identifier=source.slug,
            new_body="no link here", expected_revision=1, plan="pro",
        )
        # Hard delete the target.
        await repo.delete_note(
            user.id, 50010, foo.slug, hard=True, plan="pro",
        )
        # Rollback to the version that had [[foo]].
        await repo.rollback_to_revision(
            user_id=user.id, telegram_id=50010, identifier=source.slug,
            revision_num=1, plan="pro",
        )

    sess = session_factory()
    try:
        links = sess.execute(
            select(NoteLink).where(NoteLink.source_note_id == source.id)
        ).scalars().all()
        # The restored body has [[foo]] but foo is gone → broken link.
        assert len(links) == 1
        assert links[0].target_slug == "foo"
        assert links[0].target_note_id is None
        assert links[0].is_broken is True
    finally:
        sess.close()


async def test_unlimited_enterprise_accumulates_across_all_features(
    session_factory, vault_root
):
    """Enterprise (-1) tier never prunes, even under mixed-feature edits."""
    user = _make_user(session_factory, plan="enterprise")
    async with _session(session_factory) as s:
        repo = VaultRepository(s, vault_root)
        await repo.create_note(
            user_id=user.id, telegram_id=50011, title="Sink",
            body="", tags=None, plan="enterprise",
        )
        note = await repo.create_note(
            user_id=user.id, telegram_id=50011, title="Worker",
            body="v1 [[sink]]", tags=None, plan="enterprise",
            folder="work",
        )
        # 10 updates — beyond every tier's cap except enterprise.
        for i in range(2, 12):
            await repo.update_note(
                user_id=user.id, telegram_id=50011, identifier=note.slug,
                new_body=f"v{i} [[sink]]", expected_revision=i - 1,
                plan="enterprise",
            )

    sess = session_factory()
    try:
        revs = sess.execute(
            select(NoteRevision).where(NoteRevision.note_id == note.id)
        ).scalars().all()
        # 10 updates → 10 snapshots; no prune.
        assert len(revs) == 10
    finally:
        sess.close()
