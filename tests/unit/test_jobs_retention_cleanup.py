"""Phase 9A commit 2 — retention cleanup job unit tests.

Uses the SQLite harness pattern from test_vault_repository.py / test_vault_tool_executor.py.
The job itself is expected to be event-loop-friendly but does not require
APScheduler; we call ``run_retention_cleanup`` directly.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine, event, text as sa_text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from kycai.config.plans import get_vault_retention_days
from kycai.db.models import User, UserNote, UserPlan, UserRole
from kycai.jobs import retention_cleanup as rc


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

    async def commit(self) -> None:
        self._session.commit()

    async def refresh(self, *args, **kwargs) -> None:
        self._session.refresh(*args, **kwargs)

    async def rollback(self) -> None:
        self._session.rollback()

    async def delete(self, obj) -> None:
        self._session.delete(obj)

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

    yield engine
    engine.dispose()


@pytest.fixture
def session_factory(sqlite_engine):
    return sessionmaker(bind=sqlite_engine, expire_on_commit=False)


@pytest.fixture
def workspace_root(tmp_path) -> Path:
    return tmp_path / "workspace"


class _FactoryAdapter:
    """async_sessionmaker-compatible wrapper yielding _AsyncSessionAdapter."""

    def __init__(self, sync_factory):
        self._sync = sync_factory

    def __call__(self):
        return _AsyncSessionAdapter(self._sync())


def _make_user(factory, *, plan: str = "free", telegram_id: int = 12345) -> User:
    with factory() as s:
        u = User(
            id=uuid.uuid4(),
            telegram_id=telegram_id,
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


def _make_note(
    factory,
    *,
    user: User,
    slug: str,
    deleted_at: datetime | None,
    title: str = "Test Note",
) -> UserNote:
    with factory() as s:
        n = UserNote(
            id=uuid.uuid4(),
            user_id=user.id,
            slug=slug,
            title=title,
            tags=[],
            path=f"workspace/{user.telegram_id}/vault/{slug}.md",
            revision=1,
            size_bytes=10,
            created_at=datetime.now(timezone.utc) - timedelta(days=60),
            updated_at=datetime.now(timezone.utc) - timedelta(days=60),
            deleted_at=deleted_at,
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


# ── pure helpers ──────────────────────────────────────────────────────────────


def test_get_vault_retention_days_known_plans():
    assert get_vault_retention_days("free") == 30
    assert get_vault_retention_days("pro") == 30
    assert get_vault_retention_days("zeroclaw") == 30
    assert get_vault_retention_days("enterprise") == 90


def test_get_vault_retention_days_unknown_plan_defaults_to_free():
    assert get_vault_retention_days("does-not-exist") == 30


def test_eligible_not_deleted_is_false():
    class _U:
        plan = "free"

    class _N:
        deleted_at = None

    assert rc._eligible(_N(), _U(), datetime.now(timezone.utc)) is False


def test_eligible_inside_retention_window_is_false():
    now = datetime.now(timezone.utc)

    class _U:
        plan = "free"

    class _N:
        deleted_at = now - timedelta(days=5)

    assert rc._eligible(_N(), _U(), now) is False


def test_eligible_outside_retention_window_is_true():
    now = datetime.now(timezone.utc)

    class _U:
        plan = "free"

    class _N:
        deleted_at = now - timedelta(days=45)

    assert rc._eligible(_N(), _U(), now) is True


def test_eligible_enterprise_longer_retention():
    """Enterprise notes purge at 90 days, not 30."""
    now = datetime.now(timezone.utc)

    class _U:
        plan = "enterprise"

    class _N_60:
        deleted_at = now - timedelta(days=60)

    class _N_100:
        deleted_at = now - timedelta(days=100)

    assert rc._eligible(_N_60(), _U(), now) is False
    assert rc._eligible(_N_100(), _U(), now) is True


# ── integration-style (SQLite) ────────────────────────────────────────────────


async def test_run_retention_cleanup_purges_expired_notes(
    session_factory, workspace_root
):
    user = _make_user(session_factory, telegram_id=42001, plan="free")
    old_deleted = datetime.now(timezone.utc) - timedelta(days=45)
    note = _make_note(session_factory, user=user, slug="old-note", deleted_at=old_deleted)
    file_path = _write_vault_file(workspace_root, user.telegram_id, note.slug)

    summary = await rc.run_retention_cleanup(
        _FactoryAdapter(session_factory), workspace_root=workspace_root
    )

    assert summary["candidates"] == 1
    assert summary["purged"] == 1
    assert summary["missing_files"] == 0
    assert summary["errors"] == 0
    assert not file_path.exists()

    with session_factory() as s:
        remaining = s.execute(sa_text("SELECT count(*) FROM user_notes")).scalar()
    assert remaining == 0


async def test_run_retention_cleanup_preserves_notes_inside_window(
    session_factory, workspace_root
):
    user = _make_user(session_factory, telegram_id=42002, plan="free")
    recent_deleted = datetime.now(timezone.utc) - timedelta(days=5)
    note = _make_note(
        session_factory, user=user, slug="recent-note", deleted_at=recent_deleted
    )
    _write_vault_file(workspace_root, user.telegram_id, note.slug)

    summary = await rc.run_retention_cleanup(
        _FactoryAdapter(session_factory), workspace_root=workspace_root
    )

    assert summary["purged"] == 0
    with session_factory() as s:
        remaining = s.execute(sa_text("SELECT count(*) FROM user_notes")).scalar()
    assert remaining == 1


async def test_run_retention_cleanup_preserves_active_notes(
    session_factory, workspace_root
):
    user = _make_user(session_factory, telegram_id=42003, plan="pro")
    _make_note(session_factory, user=user, slug="active", deleted_at=None)

    summary = await rc.run_retention_cleanup(
        _FactoryAdapter(session_factory), workspace_root=workspace_root
    )

    assert summary["candidates"] == 0
    assert summary["purged"] == 0


async def test_run_retention_cleanup_missing_file_still_purges_row(
    session_factory, workspace_root
):
    user = _make_user(session_factory, telegram_id=42004, plan="free")
    _make_note(
        session_factory,
        user=user,
        slug="ghost",
        deleted_at=datetime.now(timezone.utc) - timedelta(days=45),
    )
    # Intentionally NOT writing the file — simulates disk drift.

    summary = await rc.run_retention_cleanup(
        _FactoryAdapter(session_factory), workspace_root=workspace_root
    )

    assert summary["purged"] == 1
    assert summary["missing_files"] == 1


async def test_run_retention_cleanup_mixed_batch(session_factory, workspace_root):
    user = _make_user(session_factory, telegram_id=42005, plan="free")
    now = datetime.now(timezone.utc)

    keep = _make_note(session_factory, user=user, slug="keep", deleted_at=None)
    recent = _make_note(
        session_factory, user=user, slug="recent", deleted_at=now - timedelta(days=3)
    )
    old = _make_note(
        session_factory, user=user, slug="old", deleted_at=now - timedelta(days=60)
    )
    _write_vault_file(workspace_root, user.telegram_id, keep.slug)
    _write_vault_file(workspace_root, user.telegram_id, recent.slug)
    old_file = _write_vault_file(workspace_root, user.telegram_id, old.slug)

    summary = await rc.run_retention_cleanup(
        _FactoryAdapter(session_factory), workspace_root=workspace_root
    )

    assert summary["purged"] == 1
    assert not old_file.exists()
    with session_factory() as s:
        slugs = [
            row[0]
            for row in s.execute(sa_text("SELECT slug FROM user_notes ORDER BY slug"))
        ]
    assert slugs == ["keep", "recent"]


# ── scheduler integration ────────────────────────────────────────────────────


def test_register_adds_job_to_scheduler():
    from kycai.jobs import scheduler as sched

    sched.reset_scheduler()
    sched.set_scheduler(sched.build_scheduler(None))
    try:
        rc.register()
        jobs = sched.get_scheduler().get_jobs()
        assert any(j.id == rc.JOB_ID for j in jobs)
    finally:
        sched.reset_scheduler()
