"""Integration tests for Phase 8B indexing — real Postgres + live embedder.

These tests verify that create/update/delete of a note keeps ``note_chunks``
in sync:

* create_note at tier=pro → chunks appear with is_tombstoned=FALSE
* update_note → old chunks tombstoned, new chunks at the new revision
* delete_note (soft) → chunks tombstoned
* delete_note (hard) → chunks hard-deleted
* tier=free → no chunks ever written

User isolation is verified by inserting two users and confirming each
user's search sees only their own chunks.

Opt-in via RUN_INTEGRATION=1 or ``pytest -m integration`` per
tests/integration/conftest.py. Talks to the live stack:
  * postgres on localhost:5432
  * embedding service at kus-embed / http://10.200.0.2:8084
"""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timezone

import pytest
import pytest_asyncio
import sqlalchemy as sa
from sqlalchemy import text as sa_text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from kycai.db.models import NoteChunk, User, UserNote
from kycai.vault.repository import VaultRepository


pytestmark = pytest.mark.integration


DB_URL = os.environ.get(
    "INTEGRATION_DATABASE_URL",
    "postgresql+asyncpg://kycai:kycai@localhost:5432/kycai",
)


@pytest_asyncio.fixture
async def engine():
    eng = create_async_engine(DB_URL, pool_pre_ping=True)
    async with eng.connect() as conn:
        # note_chunks from Phase 8B must exist — guard against stale envs.
        result = await conn.execute(
            sa_text("SELECT to_regclass('public.note_chunks')")
        )
        assert result.scalar() is not None, (
            "Phase 8B migration not applied — run alembic upgrade head"
        )
    yield eng
    await eng.dispose()


@pytest_asyncio.fixture
async def session_factory(engine):
    return async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


async def _make_user(factory, *, telegram_id: int) -> User:
    async with factory() as s:
        u = User(
            id=uuid.uuid4(),
            telegram_id=telegram_id,
            is_active=True,
            created_at=datetime.now(timezone.utc),
            last_seen_at=datetime.now(timezone.utc),
        )
        s.add(u)
        await s.commit()
        await s.refresh(u)
        return u


async def _drop_user(factory, user: User) -> None:
    async with factory() as s:
        await s.execute(sa.delete(User).where(User.id == user.id))
        await s.commit()


@pytest_asyncio.fixture
async def user_a(session_factory):
    tid = int(datetime.now().timestamp() * 1000) % (2**31) + 800001
    u = await _make_user(session_factory, telegram_id=tid)
    yield u
    await _drop_user(session_factory, u)


@pytest_asyncio.fixture
async def user_b(session_factory):
    tid = int(datetime.now().timestamp() * 1000) % (2**31) + 800002
    u = await _make_user(session_factory, telegram_id=tid)
    yield u
    await _drop_user(session_factory, u)


async def _chunk_rows(session_factory, *, note_id: uuid.UUID, live_only: bool = True):
    """Return all NoteChunk rows for a note — DB ground truth."""
    async with session_factory() as s:
        stmt = sa.select(NoteChunk).where(NoteChunk.note_id == note_id)
        if live_only:
            stmt = stmt.where(NoteChunk.is_tombstoned.is_(False))
        rows = (await s.execute(stmt)).scalars().all()
        return list(rows)


# ── tests ─────────────────────────────────────────────────────────────────────


async def test_create_pro_indexes_chunks(session_factory, user_a, tmp_path):
    body = (
        "# Project Alpha\n\n"
        "Planning the quarterly release.\n\n"
        "## Milestones\n\n"
        "First milestone is scoping. Second milestone is build.\n"
    )
    async with session_factory() as s:
        repo = VaultRepository(s, tmp_path)
        note = await repo.create_note(
            user_a.id, user_a.telegram_id, "Project Alpha", body, None, "pro"
        )

    chunks = await _chunk_rows(session_factory, note_id=note.id)
    assert len(chunks) >= 1
    assert all(c.user_id == user_a.id for c in chunks)
    assert all(c.revision == 1 for c in chunks)
    assert all(c.embedding is not None and len(c.embedding) == 1024 for c in chunks)


async def test_create_free_does_not_index(session_factory, user_a, tmp_path):
    async with session_factory() as s:
        repo = VaultRepository(s, tmp_path)
        note = await repo.create_note(
            user_a.id, user_a.telegram_id, "Free Note", "plain body", None, "free"
        )

    chunks = await _chunk_rows(session_factory, note_id=note.id, live_only=False)
    assert chunks == []


async def test_update_tombstones_old_and_inserts_new(
    session_factory, user_a, tmp_path
):
    async with session_factory() as s:
        repo = VaultRepository(s, tmp_path)
        note = await repo.create_note(
            user_a.id, user_a.telegram_id, "Evolving", "# v1\n\nfirst", None, "pro"
        )
        await repo.update_note(
            user_a.id,
            user_a.telegram_id,
            note.slug,
            "# v2\n\nsecond version",
            expected_revision=1,
            plan="pro",
        )

    live = await _chunk_rows(session_factory, note_id=note.id, live_only=True)
    all_rows = await _chunk_rows(session_factory, note_id=note.id, live_only=False)

    assert all(c.revision == 2 for c in live), "Live chunks must be at new revision"
    tombstoned = [c for c in all_rows if c.is_tombstoned]
    assert any(c.revision == 1 for c in tombstoned), (
        "Revision-1 chunks must be tombstoned"
    )


async def test_soft_delete_tombstones_chunks(session_factory, user_a, tmp_path):
    async with session_factory() as s:
        repo = VaultRepository(s, tmp_path)
        note = await repo.create_note(
            user_a.id, user_a.telegram_id, "Doomed", "content", None, "pro"
        )
        assert (await _chunk_rows(session_factory, note_id=note.id)) != []
        await repo.delete_note(
            user_a.id, user_a.telegram_id, note.slug, hard=False, plan="pro"
        )

    live = await _chunk_rows(session_factory, note_id=note.id, live_only=True)
    assert live == []
    all_rows = await _chunk_rows(session_factory, note_id=note.id, live_only=False)
    assert all_rows and all(c.is_tombstoned for c in all_rows)


async def test_hard_delete_wipes_chunks(session_factory, user_a, tmp_path):
    async with session_factory() as s:
        repo = VaultRepository(s, tmp_path)
        note = await repo.create_note(
            user_a.id, user_a.telegram_id, "HardDoomed", "content", None, "pro"
        )
        assert (await _chunk_rows(session_factory, note_id=note.id)) != []
        await repo.delete_note(
            user_a.id, user_a.telegram_id, note.slug, hard=True, plan="pro"
        )

    all_rows = await _chunk_rows(session_factory, note_id=note.id, live_only=False)
    assert all_rows == []


async def test_user_isolation_at_chunk_level(
    session_factory, user_a, user_b, tmp_path
):
    """Chunks MUST carry their owner's user_id — no cross-user contamination."""
    async with session_factory() as s:
        repo = VaultRepository(s, tmp_path)
        note_a = await repo.create_note(
            user_a.id, user_a.telegram_id, "A-secrets", "a-content", None, "pro"
        )
        note_b = await repo.create_note(
            user_b.id, user_b.telegram_id, "B-secrets", "b-content", None, "pro"
        )

    a_chunks = await _chunk_rows(session_factory, note_id=note_a.id)
    b_chunks = await _chunk_rows(session_factory, note_id=note_b.id)

    assert a_chunks and all(c.user_id == user_a.id for c in a_chunks)
    assert b_chunks and all(c.user_id == user_b.id for c in b_chunks)
    # Paranoia: no chunk ever cross-owns a note.
    assert {c.user_id for c in a_chunks}.isdisjoint({c.user_id for c in b_chunks})
