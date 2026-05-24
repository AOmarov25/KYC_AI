"""Phase 9A commit 3 — orphan file detection job unit tests.

Uses the same SQLite harness as test_jobs_retention_cleanup.py.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine, event, text as sa_text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from kycai.db.models import User, UserNote, UserPlan, UserRole
from kycai.jobs import orphan_detection as od


@compiles(JSONB, "sqlite")
def _sqlite_render_jsonb(type_, compiler, **kw):  # noqa: D401
    return "JSON"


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

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc) -> None:
        self._session.close()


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

# Phase 10B — note_links mirror.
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


@pytest.fixture
def sqlite_engine():
    engine = create_engine(
        "sqlite+pysqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _register(dbapi_connection, _conn_record):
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
        conn.execute(sa_text(_USERS_DDL))
        conn.execute(sa_text(_USER_NOTES_DDL))
        conn.execute(sa_text(_NOTE_LINKS_DDL))
        conn.execute(sa_text(_NOTE_REVISIONS_DDL))

    yield engine
    engine.dispose()


@pytest.fixture
def session_factory(sqlite_engine):
    return sessionmaker(bind=sqlite_engine, expire_on_commit=False)


class _FactoryAdapter:
    def __init__(self, sync_factory):
        self._sync = sync_factory

    def __call__(self):
        return _AsyncSessionAdapter(self._sync())


def _make_user(factory, *, telegram_id: int) -> User:
    with factory() as s:
        u = User(
            id=uuid.uuid4(),
            telegram_id=telegram_id,
            role=UserRole.user,
            plan=UserPlan.free,
            is_active=True,
            created_at=datetime.now(timezone.utc),
            last_seen_at=datetime.now(timezone.utc),
        )
        s.add(u)
        s.commit()
        s.refresh(u)
        return u


def _make_note(factory, *, user: User, slug: str) -> UserNote:
    with factory() as s:
        n = UserNote(
            id=uuid.uuid4(),
            user_id=user.id,
            slug=slug,
            title=slug,
            tags=[],
            path=f"workspace/{user.telegram_id}/vault/{slug}.md",
            revision=1,
            size_bytes=10,
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
            deleted_at=None,
        )
        s.add(n)
        s.commit()
        s.refresh(n)
        return n


def _write_vault_file(workspace_root: Path, telegram_id: int, slug: str) -> Path:
    vault = workspace_root / str(telegram_id) / "vault"
    vault.mkdir(parents=True, exist_ok=True)
    p = vault / f"{slug}.md"
    p.write_text("# body\n")
    return p


# ── helpers ──────────────────────────────────────────────────────────────────


def test_iter_user_vault_dirs_empty_root(tmp_path):
    assert od._iter_user_vault_dirs(tmp_path / "missing") == []


def test_iter_user_vault_dirs_skips_non_numeric_dirs(tmp_path):
    root = tmp_path / "ws"
    (root / "42" / "vault").mkdir(parents=True)
    (root / "not-a-number" / "vault").mkdir(parents=True)
    (root / "file.txt").parent.mkdir(parents=True, exist_ok=True)
    (root / "file.txt").write_text("")

    result = dict(od._iter_user_vault_dirs(root))
    assert 42 in result
    assert len(result) == 1


def test_iter_user_vault_dirs_skips_users_without_vault_subdir(tmp_path):
    root = tmp_path / "ws"
    (root / "42" / "vault").mkdir(parents=True)
    (root / "99").mkdir(parents=True)  # no vault/ subdir

    result = dict(od._iter_user_vault_dirs(root))
    assert list(result) == [42]


# ── integration-style ────────────────────────────────────────────────────────


async def test_run_orphan_detection_no_files(session_factory, tmp_path):
    summary = await od.run_orphan_detection(
        _FactoryAdapter(session_factory), workspace_root=tmp_path / "empty"
    )
    assert summary["scanned_users"] == 0
    assert summary["orphans"] == 0


async def test_run_orphan_detection_all_files_have_rows(session_factory, tmp_path):
    root = tmp_path / "ws"
    user = _make_user(session_factory, telegram_id=10001)
    _make_note(session_factory, user=user, slug="n1")
    _make_note(session_factory, user=user, slug="n2")
    _write_vault_file(root, user.telegram_id, "n1")
    _write_vault_file(root, user.telegram_id, "n2")

    summary = await od.run_orphan_detection(
        _FactoryAdapter(session_factory), workspace_root=root
    )

    assert summary["scanned_users"] == 1
    assert summary["scanned_files"] == 2
    assert summary["orphans"] == 0
    assert summary["by_user"] == {}


async def test_run_orphan_detection_finds_files_without_rows(
    session_factory, tmp_path
):
    root = tmp_path / "ws"
    user = _make_user(session_factory, telegram_id=10002)
    _make_note(session_factory, user=user, slug="known")
    _write_vault_file(root, user.telegram_id, "known")
    _write_vault_file(root, user.telegram_id, "drifted-1")
    _write_vault_file(root, user.telegram_id, "drifted-2")

    summary = await od.run_orphan_detection(
        _FactoryAdapter(session_factory), workspace_root=root
    )

    assert summary["orphans"] == 2
    assert summary["by_user"] == {10002: 2}


async def test_run_orphan_detection_does_not_delete_files(
    session_factory, tmp_path
):
    root = tmp_path / "ws"
    user = _make_user(session_factory, telegram_id=10003)
    orphan = _write_vault_file(root, user.telegram_id, "drifted")

    await od.run_orphan_detection(
        _FactoryAdapter(session_factory), workspace_root=root
    )

    # Detection must never auto-delete — the whole point of separating
    # report from action is manual review.
    assert orphan.exists()


async def test_run_orphan_detection_multiple_users(session_factory, tmp_path):
    root = tmp_path / "ws"
    u1 = _make_user(session_factory, telegram_id=10004)
    u2 = _make_user(session_factory, telegram_id=10005)
    _make_note(session_factory, user=u1, slug="a")
    _write_vault_file(root, u1.telegram_id, "a")
    _write_vault_file(root, u1.telegram_id, "orphan-1")
    _write_vault_file(root, u2.telegram_id, "orphan-2")
    _write_vault_file(root, u2.telegram_id, "orphan-3")

    summary = await od.run_orphan_detection(
        _FactoryAdapter(session_factory), workspace_root=root
    )

    assert summary["scanned_users"] == 2
    assert summary["orphans"] == 3
    assert summary["by_user"] == {10004: 1, 10005: 2}


# ── scheduler wiring ─────────────────────────────────────────────────────────


def test_register_adds_job_to_scheduler():
    from kycai.jobs import scheduler as sched

    sched.reset_scheduler()
    sched.set_scheduler(sched.build_scheduler(None))
    try:
        od.register()
        jobs = sched.get_scheduler().get_jobs()
        assert any(j.id == od.JOB_ID for j in jobs)
    finally:
        sched.reset_scheduler()
