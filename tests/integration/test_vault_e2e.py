"""End-to-end integration tests for the Obsidian vault (Phase 8A).

Runs against the LIVE Postgres container (kyc-postgres-1) and a temp
directory on local disk. Opt-in via RUN_INTEGRATION=1 or `pytest -m
integration` per tests/integration/conftest.py.

Each test creates its own User row with a fresh UUID, exercises the
vault end to end, and then the FK ON DELETE CASCADE means dropping the
user cleans up all user_notes. The tests are therefore non-destructive
to any other data in the kycai DB.
"""

from __future__ import annotations

import os
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

import pytest
import pytest_asyncio
import sqlalchemy as sa
from sqlalchemy import text as sa_text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from kycai.db.models import User
from kycai.vault.repository import (
    NoteNotFound,
    RevisionConflict,
    VaultQuotaExceeded,
    VaultRepository,
)


pytestmark = pytest.mark.integration


DB_URL = os.environ.get(
    "INTEGRATION_DATABASE_URL",
    "postgresql+asyncpg://kycai:kycai@localhost:5432/kycai",
)


@pytest_asyncio.fixture
async def engine():
    eng = create_async_engine(DB_URL, pool_pre_ping=True)
    # Sanity: the vault migration must already be applied.
    async with eng.connect() as conn:
        result = await conn.execute(sa_text("SELECT to_regclass('public.user_notes')"))
        assert result.scalar() is not None, "Run alembic upgrade head before integration"
    yield eng
    await eng.dispose()


@pytest_asyncio.fixture
async def session_factory(engine):
    return async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


@asynccontextmanager
async def _session(factory):
    async with factory() as s:
        yield s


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
    """FK cascade removes associated user_notes rows."""
    async with factory() as s:
        await s.execute(sa.delete(User).where(User.id == user.id))
        await s.commit()


@pytest_asyncio.fixture
async def user_a(session_factory):
    # Telegram IDs are bigints; use time+random to avoid UNIQUE collisions on
    # re-runs against the same DB.
    tid = int(datetime.now().timestamp() * 1000) % (2**31) + 900001
    u = await _make_user(session_factory, telegram_id=tid)
    yield u
    await _drop_user(session_factory, u)


@pytest_asyncio.fixture
async def user_b(session_factory):
    tid = int(datetime.now().timestamp() * 1000) % (2**31) + 900002
    u = await _make_user(session_factory, telegram_id=tid)
    yield u
    await _drop_user(session_factory, u)


# ── end-to-end paths ──────────────────────────────────────────────────────────


async def test_e2e_create_list_and_user_isolation(
    session_factory, user_a, user_b, tmp_path
):
    async with _session(session_factory) as s:
        repo = VaultRepository(s, tmp_path)
        await repo.create_note(
            user_a.id, user_a.telegram_id, "Note A1", "body", None, "free"
        )
        await repo.create_note(
            user_a.id, user_a.telegram_id, "Note A2", "body", None, "free"
        )
        await repo.create_note(
            user_a.id, user_a.telegram_id, "Note A3", "body", None, "free"
        )
        await repo.create_note(
            user_b.id, user_b.telegram_id, "Note B1", "body", None, "free"
        )

        a_notes, a_total = await repo.list_notes(user_a.id)
        b_notes, b_total = await repo.list_notes(user_b.id)
    assert a_total == 3
    assert b_total == 1
    assert {n.title for n in a_notes} == {"Note A1", "Note A2", "Note A3"}


async def test_e2e_cross_user_open_denied(session_factory, user_a, user_b, tmp_path):
    async with _session(session_factory) as s:
        repo = VaultRepository(s, tmp_path)
        note = await repo.create_note(
            user_a.id, user_a.telegram_id, "Secret", "body", None, "free"
        )
        with pytest.raises(NoteNotFound):
            await repo.get_note_by_slug_or_id(user_b.id, note.slug)
        with pytest.raises(NoteNotFound):
            await repo.get_note_by_slug_or_id(user_b.id, str(note.id))


async def test_e2e_optimistic_lock_conflict(session_factory, user_a, tmp_path):
    async with _session(session_factory) as s:
        repo = VaultRepository(s, tmp_path)
        note = await repo.create_note(
            user_a.id, user_a.telegram_id, "Race", "v1", None, "free"
        )
        await repo.update_note(
            user_a.id, user_a.telegram_id, note.slug, "v2", 1, "free"
        )
        with pytest.raises(RevisionConflict) as excinfo:
            await repo.update_note(
                user_a.id, user_a.telegram_id, note.slug, "v3", 1, "free"
            )
        assert excinfo.value.expected == 1
        assert excinfo.value.actual == 2


async def test_e2e_soft_delete_hides_note(session_factory, user_a, tmp_path):
    async with _session(session_factory) as s:
        repo = VaultRepository(s, tmp_path)
        note = await repo.create_note(
            user_a.id, user_a.telegram_id, "Gone", "body", None, "free"
        )
        await repo.delete_note(
            user_a.id, user_a.telegram_id, note.slug, plan="free"
        )
        _, total = await repo.list_notes(user_a.id)
        assert total == 0
        with pytest.raises(NoteNotFound):
            await repo.get_note_by_slug_or_id(user_a.id, note.slug)


async def test_e2e_free_tier_note_count_cap(
    session_factory, user_a, tmp_path, monkeypatch
):
    """Free plan caps at 50 — monkey-patch to 3 for a fast run."""
    import kycai.config.plans as plans

    monkeypatch.setitem(plans.PLANS["free"]["vault"], "max_notes", 3)

    async with _session(session_factory) as s:
        repo = VaultRepository(s, tmp_path)
        for i in range(3):
            await repo.create_note(
                user_a.id, user_a.telegram_id, f"n-{i}", "b", None, "free"
            )
        with pytest.raises(VaultQuotaExceeded) as excinfo:
            await repo.create_note(
                user_a.id, user_a.telegram_id, "overflow", "b", None, "free"
            )
        assert excinfo.value.limit_type == "max_notes"


async def test_e2e_size_limit_enforced(session_factory, user_a, tmp_path):
    huge = "x" * (64 * 1024 + 10)
    async with _session(session_factory) as s:
        repo = VaultRepository(s, tmp_path)
        with pytest.raises(VaultQuotaExceeded) as excinfo:
            await repo.create_note(
                user_a.id, user_a.telegram_id, "big", huge, None, "free"
            )
        assert excinfo.value.limit_type == "note_size_bytes"


async def test_e2e_rename_moves_file_on_disk(session_factory, user_a, tmp_path):
    async with _session(session_factory) as s:
        repo = VaultRepository(s, tmp_path)
        note = await repo.create_note(
            user_a.id, user_a.telegram_id, "Old Name", "body", None, "free"
        )
        old_slug = note.slug  # rename_note refreshes `note` in place.
        renamed = await repo.rename_note(
            user_a.id, user_a.telegram_id, old_slug, "New Name", "free"
        )
        vault = tmp_path / str(user_a.telegram_id) / "vault"
        assert (vault / "new-name.md").exists()
        assert not (vault / f"{old_slug}.md").exists()
        assert renamed.slug == "new-name"
