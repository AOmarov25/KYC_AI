"""Tests for the I7 RAG ingest worker.

Tests the per-subscription flow (`_ingest_one`) end-to-end with a
fully mocked adapter + in-memory session that records every SQL
the worker emits.  We don't spin up a real Postgres: the SQL strings
are deterministic enough to assert against.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from kycai.integrations.ingest import (
    IngestConfig,
    _chunk_text,
    _ingest_one,
    _walk,
    process_one_cycle,
)
from kycai.integrations.provider_base import (
    CloudFile,
    CloudReadResult,
)
from kycai.integrations.repository import CloudIngestSubscription


# ----------------------------- mock adapter ---------------------------------


class _MockAdapter:
    def __init__(
        self,
        *,
        children: list[CloudFile] | None = None,
        read_map: dict[str, CloudReadResult] | None = None,
    ) -> None:
        self.children = children or []
        self.read_map = read_map or {}
        self.list_calls: list[str | None] = []
        self.read_calls: list[str] = []

    async def list_resources(self, parent_id=None, *, limit=100):
        self.list_calls.append(parent_id)
        return self.children

    async def read_resource(self, resource_id):
        self.read_calls.append(resource_id)
        return self.read_map[resource_id]


# ----------------------------- mock session --------------------------------


class _MockSession:
    """Mimics SQLAlchemy AsyncSession.execute + commit; records every
    statement so tests can assert the SQL flow."""

    def __init__(self) -> None:
        self.executed: list[tuple[str, dict[str, Any]]] = []
        self.committed = False
        self._provider_response = "gdrive"
        # Statement-to-result mapping keyed by substring of the SQL.
        self._results: dict[str, Any] = {}

    def set_provider(self, provider: str) -> None:
        self._provider_response = provider

    async def execute(self, stmt, params=None):
        sql = str(stmt)
        self.executed.append((sql, dict(params or {})))
        return _MockResult(self._provider_response if "FROM cloud_connections" in sql else None)

    async def commit(self) -> None:
        self.committed = True

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return None


class _MockResult:
    def __init__(self, provider: str | None) -> None:
        self._provider = provider

    def mappings(self):
        return self

    def one_or_none(self):
        if self._provider:
            return {"provider": self._provider}
        return None


# ----------------------------- fixtures ------------------------------------


def _make_sub(
    *,
    sub_id: uuid.UUID | None = None,
    last_synced_at: datetime | None = None,
    resource_kind: str = "folder",
) -> CloudIngestSubscription:
    return CloudIngestSubscription(
        id=sub_id or uuid.uuid4(),
        connection_id=uuid.uuid4(),
        user_tid=42,
        resource_kind=resource_kind,
        resource_id="folder-id",
        resource_label="Work",
        last_synced_at=last_synced_at,
        next_sync_at=datetime.now(UTC),
        cursor=None,
        error_count=0,
        last_error=None,
        status="active",
        created_at=datetime.now(UTC),
    )


# ----------------------------- chunking -----------------------------------


def test_chunk_text_basic() -> None:
    chunks = _chunk_text("a" * 5000, size=1500, overlap=150)
    assert len(chunks) >= 3
    for c in chunks:
        assert len(c) <= 1500


def test_chunk_text_empty() -> None:
    assert _chunk_text("", size=1500, overlap=150) == []


def test_chunk_text_under_size() -> None:
    assert _chunk_text("hello", size=1500, overlap=150) == ["hello"]


# ----------------------------- _walk ---------------------------------------


@pytest.mark.asyncio
async def test_walk_folder_filters_by_modified() -> None:
    cutoff = datetime(2026, 5, 1, tzinfo=UTC)
    children = [
        CloudFile(
            id="newer",
            name="A.txt",
            is_folder=False,
            modified_at=datetime(2026, 5, 10, tzinfo=UTC),
        ),
        CloudFile(
            id="older",
            name="B.txt",
            is_folder=False,
            modified_at=datetime(2026, 4, 20, tzinfo=UTC),
        ),
        CloudFile(
            id="folder1",
            name="docs",
            is_folder=True,
        ),
    ]
    adapter = _MockAdapter(children=children)
    sub = _make_sub(last_synced_at=cutoff)
    files = await _walk(adapter, sub)
    assert [f.id for f in files] == ["newer"]


@pytest.mark.asyncio
async def test_walk_repo_returns_single_resource() -> None:
    adapter = _MockAdapter()
    sub = _make_sub(resource_kind="repo")
    sub = CloudIngestSubscription(
        id=sub.id,
        connection_id=sub.connection_id,
        user_tid=sub.user_tid,
        resource_kind="repo",
        resource_id="alice/foo",
        resource_label="alice/foo",
        last_synced_at=None,
        next_sync_at=sub.next_sync_at,
        cursor=None,
        error_count=0,
        last_error=None,
        status="active",
        created_at=sub.created_at,
    )
    files = await _walk(adapter, sub)
    assert len(files) == 1
    assert files[0].id == "alice/foo"


@pytest.mark.asyncio
async def test_walk_channel_returns_single_resource() -> None:
    adapter = _MockAdapter()
    sub = CloudIngestSubscription(
        id=uuid.uuid4(),
        connection_id=uuid.uuid4(),
        user_tid=42,
        resource_kind="channel",
        resource_id="C0001",
        resource_label="general",
        last_synced_at=None,
        next_sync_at=datetime.now(UTC),
        cursor=None,
        error_count=0,
        last_error=None,
        status="active",
        created_at=datetime.now(UTC),
    )
    files = await _walk(adapter, sub)
    assert len(files) == 1


# ----------------------------- _ingest_one --------------------------------


@pytest.mark.asyncio
async def test_ingest_one_writes_chunks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Happy path: build_adapter returns our mock, _walk yields one
    file, _persist_chunks issues a DELETE + INSERTs."""
    sub = _make_sub()
    session = _MockSession()

    children = [
        CloudFile(id="file1", name="doc.txt", is_folder=False)
    ]
    read_map = {
        "file1": CloudReadResult(
            file=children[0],
            text="hello " * 500,  # ~3000 chars → 2-3 chunks
            binary_url=None,
        )
    }
    adapter = _MockAdapter(children=children, read_map=read_map)

    from kycai.integrations import ingest as ingest_mod

    async def _stub_build(*args, **kwargs):
        return adapter

    monkeypatch.setattr(ingest_mod, "build_adapter", _stub_build)

    await _ingest_one(
        sub,
        session=session,
        settings=None,  # not read in the happy path
        config=IngestConfig(chunk_chars=1500, chunk_overlap=150),
    )

    # SQL flow we expect:
    #   1) SELECT provider FROM cloud_connections
    #   2) DELETE FROM cloud_chunks WHERE subscription_id=… AND resource_id=…
    #   3) INSERT INTO cloud_chunks … (1-3 rows)
    #   4) UPDATE cloud_ingest_subscriptions SET last_synced_at … (success)
    sql_concat = " ".join(s.upper() for s, _ in session.executed)
    assert "SELECT PROVIDER FROM CLOUD_CONNECTIONS" in sql_concat
    assert "DELETE FROM CLOUD_CHUNKS" in sql_concat
    assert "INSERT INTO CLOUD_CHUNKS" in sql_concat
    assert "UPDATE CLOUD_INGEST_SUBSCRIPTIONS" in sql_concat
    assert session.committed


@pytest.mark.asyncio
async def test_ingest_one_skips_binary_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sub = _make_sub()
    session = _MockSession()

    children = [
        CloudFile(id="bin1", name="huge.zip", is_folder=False)
    ]
    read_map = {
        "bin1": CloudReadResult(
            file=children[0], text=None, binary_url="https://x/bin1"
        )
    }
    adapter = _MockAdapter(children=children, read_map=read_map)

    from kycai.integrations import ingest as ingest_mod
    monkeypatch.setattr(
        ingest_mod, "build_adapter",
        lambda *a, **kw: _stub_resolve(adapter),
    )

    await _ingest_one(sub, session=session, settings=None, config=IngestConfig())
    inserts = [s for s, _ in session.executed if "INSERT INTO cloud_chunks" in s]
    assert inserts == []  # no text → no chunks


@pytest.mark.asyncio
async def test_ingest_one_connection_missing_marks_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sub = _make_sub()
    session = _MockSession()

    from kycai.integrations import ingest as ingest_mod
    from kycai.integrations.adapter_factory import ConnectionMissing

    async def _stub(*a, **kw):
        raise ConnectionMissing("no row")

    monkeypatch.setattr(ingest_mod, "build_adapter", _stub)

    await _ingest_one(sub, session=session, settings=None, config=IngestConfig())
    # Should have updated subscription with status=error + backoff.
    update_sql = [
        (s, p) for s, p in session.executed
        if "UPDATE cloud_ingest_subscriptions" in s
    ]
    assert update_sql
    assert update_sql[0][1].get("status") == "error"
    assert "no row" in update_sql[0][1].get("err", "")


# Helper that wraps a plain object as an awaitable result.
async def _stub_resolve(value):
    return value


# ----------------------------- process_one_cycle --------------------------


@pytest.mark.asyncio
async def test_process_one_cycle_returns_zero_when_no_subs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sessions: list[_MockSession] = []

    def factory():
        s = _MockSession()
        sessions.append(s)
        return s

    from kycai.integrations import ingest as ingest_mod

    async def _no_subs(session, *, batch):
        return []

    monkeypatch.setattr(ingest_mod, "due_subscriptions", _no_subs)
    processed = await process_one_cycle(
        session_factory=factory,
        settings=None,
        config=IngestConfig(),
    )
    assert processed == 0


@pytest.mark.asyncio
async def test_process_one_cycle_isolates_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failure on subscription 1 doesn't stop subscription 2."""
    sub1 = _make_sub()
    sub2 = _make_sub()

    sessions: list[_MockSession] = []

    def factory():
        s = _MockSession()
        sessions.append(s)
        return s

    from kycai.integrations import ingest as ingest_mod

    async def _due(session, *, batch):
        return [sub1, sub2]

    call_count = {"n": 0}

    async def _one(sub, **kw):
        call_count["n"] += 1
        if sub.id == sub1.id:
            raise RuntimeError("boom")

    monkeypatch.setattr(ingest_mod, "due_subscriptions", _due)
    monkeypatch.setattr(ingest_mod, "_ingest_one", _one)

    processed = await process_one_cycle(
        session_factory=factory,
        settings=None,
        config=IngestConfig(),
    )
    # Sub1 fails, sub2 succeeds → processed = 1.
    assert processed == 1
    assert call_count["n"] == 2
