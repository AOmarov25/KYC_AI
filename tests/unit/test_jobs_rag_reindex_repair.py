"""Phase 9A commit 4 — RAG reindex repair job tests.

The reindex callable is substituted with a fake so these tests never
touch the live embedding endpoint.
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

from kycai.db.models import User, UserNote, UserPlan, UserRole
from kycai.jobs import rag_reindex_repair as rr


@compiles(JSONB, "sqlite")
def _sqlite_render_jsonb(type_, compiler, **kw):  # noqa: D401
    return "JSON"


# Treat pgvector Vector type as plain TEXT under SQLite.
from pgvector.sqlalchemy import Vector  # type: ignore


@compiles(Vector, "sqlite")
def _sqlite_render_vector(type_, compiler, **kw):  # noqa: D401
    return "TEXT"


class _AsyncSessionAdapter:
    def __init__(self, session: Session) -> None:
        self._session = session

    async def execute(self, *args, **kwargs):
        return self._session.execute(*args, **kwargs)

    async def get(self, entity, pk):
        return self._session.get(entity, pk)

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

_NOTE_CHUNKS_DDL = """
CREATE TABLE note_chunks (
    id BLOB PRIMARY KEY,
    note_id BLOB NOT NULL,
    user_id BLOB NOT NULL,
    chunk_index INTEGER NOT NULL,
    revision INTEGER NOT NULL,
    content TEXT NOT NULL,
    heading_path JSON NOT NULL DEFAULT '[]',
    token_count INTEGER NOT NULL DEFAULT 0,
    embedding TEXT,
    is_tombstoned BOOLEAN NOT NULL DEFAULT 0,
    created_at DATETIME NOT NULL DEFAULT (NOW()),
    tombstoned_at DATETIME,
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
        conn.execute(sa_text(_NOTE_CHUNKS_DDL))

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
            plan=UserPlan.pro,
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
    revision: int = 1,
    updated_minutes_ago: int = 30,
) -> UserNote:
    with factory() as s:
        now = datetime.now(timezone.utc)
        n = UserNote(
            id=uuid.uuid4(),
            user_id=user.id,
            slug=slug,
            title=slug,
            tags=[],
            path=f"workspace/{user.telegram_id}/vault/{slug}.md",
            revision=revision,
            size_bytes=10,
            created_at=now - timedelta(hours=1),
            updated_at=now - timedelta(minutes=updated_minutes_ago),
            deleted_at=None,
        )
        s.add(n)
        s.commit()
        s.refresh(n)
        return n


def _insert_chunk(
    factory,
    *,
    note: UserNote,
    user_id,
    revision: int,
    embedding_null: bool,
    tombstoned: bool = False,
) -> None:
    from kycai.db.models import NoteChunk

    with factory() as s:
        chunk = NoteChunk(
            id=uuid.uuid4(),
            note_id=note.id,
            user_id=user_id,
            chunk_index=0,
            revision=revision,
            content="body",
            heading_path=[],
            token_count=1,
            embedding=None if embedding_null else [0.0] * 1024,
            is_tombstoned=tombstoned,
            created_at=datetime.now(timezone.utc),
        )
        s.add(chunk)
        s.commit()


def _write_vault_file(workspace_root: Path, telegram_id: int, slug: str) -> Path:
    vault = workspace_root / str(telegram_id) / "vault"
    vault.mkdir(parents=True, exist_ok=True)
    p = vault / f"{slug}.md"
    p.write_text("---\ntitle: x\n---\n\n# body\n\nword word word\n")
    return p


class _FakeReindex:
    """Capture calls so tests can verify without hitting the real indexer."""

    def __init__(self, *, fail: bool = False) -> None:
        self.calls: list[tuple[uuid.UUID, str]] = []
        self.fail = fail

    async def __call__(self, session, note, body):
        self.calls.append((note.id, body))
        if self.fail:
            raise RuntimeError("synthetic reindex failure")
        return 1


# ── find_notes_needing_repair ────────────────────────────────────────────────


async def test_find_candidates_picks_up_null_embeddings(session_factory):
    user = _make_user(session_factory, telegram_id=50001)
    note = _make_note(session_factory, user=user, slug="a", updated_minutes_ago=30)
    _insert_chunk(
        session_factory, note=note, user_id=user.id, revision=1, embedding_null=True
    )

    async with _AsyncSessionAdapter(session_factory()) as s:
        result = await rr.find_notes_needing_repair(s)

    slugs = [n.slug for n in result]
    assert slugs == ["a"]


async def test_find_candidates_ignores_notes_with_all_embeddings_present(
    session_factory,
):
    user = _make_user(session_factory, telegram_id=50002)
    note = _make_note(session_factory, user=user, slug="done", updated_minutes_ago=30)
    _insert_chunk(
        session_factory, note=note, user_id=user.id, revision=1, embedding_null=False
    )

    async with _AsyncSessionAdapter(session_factory()) as s:
        result = await rr.find_notes_needing_repair(s)

    assert result == []


async def test_find_candidates_ignores_old_revision_null_embeddings(session_factory):
    """A NULL embedding on a stale revision is not a defect."""
    user = _make_user(session_factory, telegram_id=50003)
    note = _make_note(
        session_factory, user=user, slug="updated", revision=2, updated_minutes_ago=30
    )
    # old revision with NULL embedding — should be ignored (revision mismatch)
    _insert_chunk(
        session_factory, note=note, user_id=user.id, revision=1, embedding_null=True
    )
    _insert_chunk(
        session_factory, note=note, user_id=user.id, revision=2, embedding_null=False
    )

    async with _AsyncSessionAdapter(session_factory()) as s:
        result = await rr.find_notes_needing_repair(s)

    assert result == []


async def test_find_candidates_ignores_tombstoned_chunks(session_factory):
    user = _make_user(session_factory, telegram_id=50004)
    note = _make_note(session_factory, user=user, slug="tmb", updated_minutes_ago=30)
    _insert_chunk(
        session_factory,
        note=note,
        user_id=user.id,
        revision=1,
        embedding_null=True,
        tombstoned=True,
    )

    async with _AsyncSessionAdapter(session_factory()) as s:
        result = await rr.find_notes_needing_repair(s)

    assert result == []


async def test_find_candidates_excludes_recently_updated_notes(session_factory):
    """Fresh writes may still be indexing — don't fight the live path."""
    user = _make_user(session_factory, telegram_id=50005)
    note = _make_note(session_factory, user=user, slug="fresh", updated_minutes_ago=2)
    _insert_chunk(
        session_factory, note=note, user_id=user.id, revision=1, embedding_null=True
    )

    async with _AsyncSessionAdapter(session_factory()) as s:
        result = await rr.find_notes_needing_repair(s)

    assert result == []


async def test_find_candidates_excludes_soft_deleted_notes(session_factory):
    user = _make_user(session_factory, telegram_id=50006)
    with session_factory() as s:
        note = UserNote(
            id=uuid.uuid4(),
            user_id=user.id,
            slug="dead",
            title="dead",
            tags=[],
            path=f"workspace/{user.telegram_id}/vault/dead.md",
            revision=1,
            size_bytes=10,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
            updated_at=datetime.now(timezone.utc) - timedelta(minutes=30),
            deleted_at=datetime.now(timezone.utc),
        )
        s.add(note)
        s.commit()
        s.refresh(note)
    _insert_chunk(
        session_factory, note=note, user_id=user.id, revision=1, embedding_null=True
    )

    async with _AsyncSessionAdapter(session_factory()) as s:
        result = await rr.find_notes_needing_repair(s)

    assert result == []


# ── repair_one_note / run_rag_reindex_repair ─────────────────────────────────


async def test_repair_one_note_happy_path(session_factory, tmp_path):
    root = tmp_path / "ws"
    user = _make_user(session_factory, telegram_id=51001)
    note = _make_note(session_factory, user=user, slug="good")
    _write_vault_file(root, user.telegram_id, "good")

    fake = _FakeReindex()
    async with _AsyncSessionAdapter(session_factory()) as s:
        outcome = await rr.repair_one_note(
            s, note, workspace_root=root, reindex=fake
        )

    assert outcome == "repaired"
    assert len(fake.calls) == 1


async def test_repair_one_note_missing_file(session_factory, tmp_path):
    root = tmp_path / "ws"
    user = _make_user(session_factory, telegram_id=51002)
    note = _make_note(session_factory, user=user, slug="ghost")
    # No vault file written.

    fake = _FakeReindex()
    async with _AsyncSessionAdapter(session_factory()) as s:
        outcome = await rr.repair_one_note(
            s, note, workspace_root=root, reindex=fake
        )

    assert outcome == "missing_file"
    assert fake.calls == []


async def test_repair_one_note_failed_reindex(session_factory, tmp_path):
    root = tmp_path / "ws"
    user = _make_user(session_factory, telegram_id=51003)
    note = _make_note(session_factory, user=user, slug="flake")
    _write_vault_file(root, user.telegram_id, "flake")

    fake = _FakeReindex(fail=True)
    async with _AsyncSessionAdapter(session_factory()) as s:
        outcome = await rr.repair_one_note(
            s, note, workspace_root=root, reindex=fake
        )

    assert outcome == "failed"


async def test_run_repair_processes_batch(session_factory, tmp_path):
    root = tmp_path / "ws"
    user = _make_user(session_factory, telegram_id=52001)
    for slug in ("a", "b"):
        note = _make_note(session_factory, user=user, slug=slug)
        _insert_chunk(
            session_factory,
            note=note,
            user_id=user.id,
            revision=1,
            embedding_null=True,
        )
        _write_vault_file(root, user.telegram_id, slug)

    fake = _FakeReindex()
    summary = await rr.run_rag_reindex_repair(
        _FactoryAdapter(session_factory),
        workspace_root=root,
        reindex=fake,
    )

    assert summary["candidates"] == 2
    assert summary["repaired"] == 2
    assert summary["failed"] == 0


# ── scheduler wiring ─────────────────────────────────────────────────────────


def test_register_adds_job():
    from kycai.jobs import scheduler as sched

    sched.reset_scheduler()
    sched.set_scheduler(sched.build_scheduler(None))
    try:
        rr.register()
        jobs = sched.get_scheduler().get_jobs()
        assert any(j.id == rr.JOB_ID for j in jobs)
    finally:
        sched.reset_scheduler()
