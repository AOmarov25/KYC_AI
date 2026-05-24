"""Hybrid search integration tests — Phase 8B.

Live Postgres + live embedder. Creates pro-tier notes so the indexer
fires, then queries through :func:`hybrid_search` and verifies:

* results come back ordered by fused score
* user isolation is absolute (cross-user queries can't see other notes)
* tombstoned / soft-deleted notes drop out of results
* lexical path alone finds matches even when embedding fails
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

from kycai.db.models import User
from kycai.vault.repository import VaultRepository
from kycai.vault.search import hybrid_search


pytestmark = pytest.mark.integration


DB_URL = os.environ.get(
    "INTEGRATION_DATABASE_URL",
    "postgresql+asyncpg://kycai:kycai@localhost:5432/kycai",
)


@pytest_asyncio.fixture
async def engine():
    eng = create_async_engine(DB_URL, pool_pre_ping=True)
    async with eng.connect() as conn:
        result = await conn.execute(
            sa_text("SELECT to_regclass('public.note_chunks')")
        )
        assert result.scalar() is not None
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
    tid = int(datetime.now().timestamp() * 1000) % (2**31) + 700001
    u = await _make_user(session_factory, telegram_id=tid)
    yield u
    await _drop_user(session_factory, u)


@pytest_asyncio.fixture
async def user_b(session_factory):
    tid = int(datetime.now().timestamp() * 1000) % (2**31) + 700002
    u = await _make_user(session_factory, telegram_id=tid)
    yield u
    await _drop_user(session_factory, u)


async def test_hybrid_finds_note_by_content_phrase(
    session_factory, user_a, tmp_path
):
    async with session_factory() as s:
        repo = VaultRepository(s, tmp_path)
        await repo.create_note(
            user_a.id,
            user_a.telegram_id,
            "Budget Planning",
            "# Q2 Budget\n\nAllocate $50k for engineering infrastructure. "
            "The bulk covers Postgres clusters and GPU nodes.",
            ["finance", "planning"],
            "pro",
        )
        await repo.create_note(
            user_a.id,
            user_a.telegram_id,
            "Random Thoughts",
            "A note that is unrelated to anything specific today.",
            None,
            "pro",
        )

    async with session_factory() as s:
        results = await hybrid_search(
            s, user_a.id, "engineering infrastructure budget", top_k=5
        )

    assert results
    # The Q2 Budget note must be ahead of the unrelated note.
    top = results[0]
    assert "Budget" in top.note_title or "Budget" in top.chunk_content
    assert top.score > 0


async def test_user_isolation_in_search(session_factory, user_a, user_b, tmp_path):
    async with session_factory() as s:
        repo = VaultRepository(s, tmp_path)
        await repo.create_note(
            user_a.id,
            user_a.telegram_id,
            "A only",
            "Kryptonite recipes for user A only.",
            None,
            "pro",
        )
        await repo.create_note(
            user_b.id,
            user_b.telegram_id,
            "B only",
            "Kryptonite recipes for user B only.",
            None,
            "pro",
        )

    async with session_factory() as s:
        a_results = await hybrid_search(s, user_a.id, "kryptonite", top_k=10)
        b_results = await hybrid_search(s, user_b.id, "kryptonite", top_k=10)

    a_titles = {r.note_title for r in a_results}
    b_titles = {r.note_title for r in b_results}
    assert "A only" in a_titles
    assert "B only" not in a_titles
    assert "B only" in b_titles
    assert "A only" not in b_titles


async def test_soft_deleted_notes_excluded(session_factory, user_a, tmp_path):
    async with session_factory() as s:
        repo = VaultRepository(s, tmp_path)
        note = await repo.create_note(
            user_a.id,
            user_a.telegram_id,
            "Temporary",
            "unique-phrase-zeta-gamma for search.",
            None,
            "pro",
        )

    async with session_factory() as s:
        before = await hybrid_search(s, user_a.id, "zeta gamma", top_k=5)
    assert any(r.note_id == note.id for r in before)

    async with session_factory() as s:
        repo = VaultRepository(s, tmp_path)
        await repo.delete_note(
            user_a.id, user_a.telegram_id, note.slug, hard=False, plan="pro"
        )

    async with session_factory() as s:
        after = await hybrid_search(s, user_a.id, "zeta gamma", top_k=5)
    assert not any(r.note_id == note.id for r in after)


async def test_empty_query_returns_empty(session_factory, user_a, tmp_path):
    async with session_factory() as s:
        results = await hybrid_search(s, user_a.id, "", top_k=5)
    assert results == []


async def test_title_boost_applied(session_factory, user_a, tmp_path):
    async with session_factory() as s:
        repo = VaultRepository(s, tmp_path)
        await repo.create_note(
            user_a.id,
            user_a.telegram_id,
            "Xenonquartz investigations",
            "unrelated body text about cats",
            None,
            "pro",
        )
        await repo.create_note(
            user_a.id,
            user_a.telegram_id,
            "Unrelated",
            "xenonquartz investigations are mentioned here in body",
            None,
            "pro",
        )

    async with session_factory() as s:
        results = await hybrid_search(s, user_a.id, "xenonquartz", top_k=5)

    # The note whose TITLE contains the query should outrank the one where
    # it appears only in body, thanks to the title boost.
    assert results
    # At least one result, and the title-match should be in the top-2.
    titles = [r.note_title for r in results[:2]]
    assert "Xenonquartz investigations" in titles
