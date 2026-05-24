"""Integration coverage for non-Latin slug handling (Phase 9 slug-fix).

Simulates the failure found during Phase 8C smoke: the LLM called
``vault_create_note`` with Russian titles like "План на завтра" and
``slugify`` raised ``VaultPathError`` because the pre-fix implementation
stripped all Cyrillic. After the fix the call must succeed on the first
attempt against real Postgres.

Opt-in: run with ``RUN_INTEGRATION=1`` or ``pytest -m integration``.
"""

from __future__ import annotations

import os
import re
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
from kycai.vault.paths import safe_note_path, vault_path_for_user
from kycai.vault.repository import VaultRepository


pytestmark = pytest.mark.integration


DB_URL = os.environ.get(
    "INTEGRATION_DATABASE_URL",
    "postgresql+asyncpg://kycai:kycai@localhost:5432/kycai",
)

_TIMESTAMP_FALLBACK_RE = re.compile(r"^note-\d{8}-\d{6}$")


@pytest_asyncio.fixture
async def engine():
    eng = create_async_engine(DB_URL, pool_pre_ping=True)
    async with eng.connect() as conn:
        result = await conn.execute(sa_text("SELECT to_regclass('public.user_notes')"))
        assert result.scalar() is not None, "Run alembic upgrade head first"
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
    async with factory() as s:
        await s.execute(sa.delete(User).where(User.id == user.id))
        await s.commit()


@pytest_asyncio.fixture
async def russian_user(session_factory):
    tid = int(datetime.now().timestamp() * 1000) % (2**31) + 900101
    u = await _make_user(session_factory, telegram_id=tid)
    yield u
    await _drop_user(session_factory, u)


@pytest_asyncio.fixture
async def jp_user(session_factory):
    tid = int(datetime.now().timestamp() * 1000) % (2**31) + 900102
    u = await _make_user(session_factory, telegram_id=tid)
    yield u
    await _drop_user(session_factory, u)


# ── Russian (Cyrillic transliteration) ────────────────────────────────────────


async def test_create_note_russian_title_succeeds(
    session_factory, russian_user, tmp_path
):
    """Reproduces the failed Phase 8C smoke scenario: 'План на завтра'."""
    async with _session(session_factory) as s:
        repo = VaultRepository(s, tmp_path)
        note = await repo.create_note(
            user_id=russian_user.id,
            telegram_id=russian_user.telegram_id,
            title="План на завтра",
            body="- встреча в 10\n- созвон в 15\n- обед в 13",
            tags=["plan"],
            plan="free",
        )

    # Slug transliterated, DB row present.
    assert note.slug == "plan-na-zavtra"
    assert note.title == "План на завтра"
    assert note.revision == 1

    # File exists at the expected safe path.
    vault = vault_path_for_user(tmp_path, russian_user.telegram_id)
    file_path = safe_note_path(vault, note.slug)
    assert file_path.exists()
    body_on_disk = file_path.read_text(encoding="utf-8")
    assert "встреча в 10" in body_on_disk


# ── Japanese (timestamp fallback) ─────────────────────────────────────────────


async def test_create_note_japanese_title_uses_timestamp_fallback(
    session_factory, jp_user, tmp_path
):
    """Titles with no ASCII remainder land on note-YYYYMMDD-HHMMSS."""
    async with _session(session_factory) as s:
        repo = VaultRepository(s, tmp_path)
        note = await repo.create_note(
            user_id=jp_user.id,
            telegram_id=jp_user.telegram_id,
            title="日本語",
            body="body",
            tags=None,
            plan="free",
        )

    assert _TIMESTAMP_FALLBACK_RE.match(note.slug), (
        f"expected timestamp-fallback slug, got {note.slug!r}"
    )
    assert note.title == "日本語"

    vault = vault_path_for_user(tmp_path, jp_user.telegram_id)
    file_path = safe_note_path(vault, note.slug)
    assert file_path.exists()
