"""Tests for RAG store user isolation.

Uses mocked AsyncSession to inspect generated SQL without a real Postgres DB.
"""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, MagicMock

from kycai.rag.store import RagStore


def make_session(rows: list | None = None) -> AsyncMock:
    """Return a minimal AsyncSession mock that returns *rows* from scalars().all()."""
    session = AsyncMock()

    result_mock = MagicMock()
    result_mock.scalars.return_value.all.return_value = rows or []

    scalar_mock = MagicMock()
    scalar_mock.scalar_one_or_none.return_value = None

    session.execute = AsyncMock(return_value=result_mock)
    session.scalar = AsyncMock(return_value=None)
    session.add = MagicMock()
    session.commit = AsyncMock()
    return session


# ── helpers to inspect SQL ────────────────────────────────────────────────────


def _get_executed_stmt(session: AsyncMock, call_index: int = 0):
    """Return the SQLAlchemy statement passed to session.execute()."""
    return session.execute.call_args_list[call_index][0][0]


def _sql_str(stmt) -> str:
    """Compile statement to string using a generic dialect."""
    return str(stmt.compile(compile_kwargs={"literal_binds": True}))


# ── upsert ────────────────────────────────────────────────────────────────────


async def test_upsert_checks_existing_by_user_id() -> None:
    """upsert() must query with user_id before inserting."""
    store = RagStore()
    session = make_session()
    user_id = uuid.uuid4()

    await store.upsert(session, user_id, "hello world")

    # First execute call should be the SELECT for existing row
    stmt = _get_executed_stmt(session, 0)
    sql = _sql_str(stmt)
    assert user_id.hex in sql, "user_id must appear in upsert SELECT"


# ── search ────────────────────────────────────────────────────────────────────


async def test_search_filters_by_user_id() -> None:
    """search() WHERE clause must include user_id."""
    store = RagStore()
    session = make_session()
    user_id = uuid.uuid4()

    await store.search(session, user_id, "query text")

    stmt = _get_executed_stmt(session, 0)
    sql = _sql_str(stmt)
    assert user_id.hex in sql, "user_id must appear in search WHERE clause"


async def test_search_user_a_cannot_see_user_b_rows() -> None:
    """Calling search with user_a_id and user_b_id produces separate queries."""
    store = RagStore()
    user_a = uuid.uuid4()
    user_b = uuid.uuid4()

    session_a = make_session()
    session_b = make_session()

    await store.search(session_a, user_a, "find this")
    await store.search(session_b, user_b, "find this")

    sql_a = _sql_str(_get_executed_stmt(session_a, 0))
    sql_b = _sql_str(_get_executed_stmt(session_b, 0))

    assert user_a.hex in sql_a
    assert user_b.hex in sql_b
    # Cross-contamination: user_b's id must not appear in user_a's query
    assert user_b.hex not in sql_a
    assert user_a.hex not in sql_b


# ── delete_all ────────────────────────────────────────────────────────────────


async def test_delete_all_filters_by_user_id() -> None:
    store = RagStore()
    session = make_session()
    user_id = uuid.uuid4()

    await store.delete_all(session, user_id)

    session.execute.assert_called_once()
    stmt = _get_executed_stmt(session, 0)
    sql = _sql_str(stmt)
    assert user_id.hex in sql, "user_id must appear in delete WHERE clause"
