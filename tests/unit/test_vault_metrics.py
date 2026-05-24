"""Prometheus-metric emission for the Obsidian vault (Phase 8A).

We exercise the repository under the same SQLite harness used in
test_vault_repository.py, then read the metric counters before and after
to prove instrumentation is wired up.
"""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import AsyncIterator

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from kycai.db.models import User, UserPlan, UserRole
from kycai.vault.metrics import (
    vault_note_conflict_total,
    vault_note_create_total,
    vault_note_delete_total,
    vault_note_update_total,
    vault_quota_exceeded_total,
    vault_revisions_created_total,
    vault_revisions_pruned_total,
    vault_rollbacks_total,
)
from kycai.vault.repository import RevisionConflict, VaultRepository


@compiles(JSONB, "sqlite")
def _sqlite_render_jsonb(type_, compiler, **kw):
    return "JSON"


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


@pytest.fixture
def sqlite_engine():
    engine = create_engine(
        "sqlite+pysqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _register(dbapi_connection, _conn_record) -> None:
        dbapi_connection.create_function(
            "NOW", 0, lambda: datetime.now(timezone.utc).isoformat()
        )
        dbapi_connection.create_function("gen_random_uuid", 0, lambda: str(uuid.uuid4()))

    with engine.begin() as conn:
        conn.execute(text(_USERS_DDL))
        conn.execute(text(_USER_NOTES_DDL))
        conn.execute(text(_NOTE_LINKS_DDL))
        conn.execute(text(_NOTE_REVISIONS_DDL))
    yield engine
    engine.dispose()


@pytest.fixture
def session_factory(sqlite_engine):
    return sessionmaker(bind=sqlite_engine, expire_on_commit=False)


@asynccontextmanager
async def _session(factory) -> AsyncIterator[_AsyncSessionAdapter]:
    s = factory()
    try:
        yield _AsyncSessionAdapter(s)
    finally:
        s.close()


def _make_user(factory) -> User:
    with factory() as s:
        u = User(
            id=uuid.uuid4(),
            telegram_id=int(str(uuid.uuid4().int)[:10]),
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


def _counter_value(counter, **labels) -> float:
    # prometheus_client's public API for reading a labelled counter:
    return counter.labels(**labels)._value.get()


async def test_create_increments_tier_counter(session_factory, tmp_path):
    user = _make_user(session_factory)
    before = _counter_value(vault_note_create_total, tier="free")

    async with _session(session_factory) as s:
        repo = VaultRepository(s, tmp_path / "ws")
        await repo.create_note(
            user_id=user.id,
            telegram_id=21001,
            title="Metric Note",
            body="b",
            tags=None,
            plan="free",
        )

    after = _counter_value(vault_note_create_total, tier="free")
    assert after == before + 1


async def test_update_and_conflict_counters(session_factory, tmp_path):
    user = _make_user(session_factory)
    before_upd = _counter_value(vault_note_update_total, tier="free")
    before_conf = _counter_value(vault_note_conflict_total, tier="free")

    async with _session(session_factory) as s:
        repo = VaultRepository(s, tmp_path / "ws")
        note = await repo.create_note(
            user_id=user.id,
            telegram_id=21002,
            title="U",
            body="v1",
            tags=None,
            plan="free",
        )
        await repo.update_note(
            user_id=user.id,
            telegram_id=21002,
            identifier=note.slug,
            new_body="v2",
            expected_revision=1,
            plan="free",
        )
        with pytest.raises(RevisionConflict):
            await repo.update_note(
                user_id=user.id,
                telegram_id=21002,
                identifier=note.slug,
                new_body="v3",
                expected_revision=1,  # stale
                plan="free",
            )

    assert _counter_value(vault_note_update_total, tier="free") == before_upd + 1
    assert _counter_value(vault_note_conflict_total, tier="free") == before_conf + 1


async def test_quota_exceeded_emits_labelled_counter(session_factory, tmp_path):
    user = _make_user(session_factory)
    before = _counter_value(
        vault_quota_exceeded_total, tier="free", limit_type="note_size_bytes"
    )

    async with _session(session_factory) as s:
        repo = VaultRepository(s, tmp_path / "ws")
        from kycai.vault.repository import VaultQuotaExceeded

        with pytest.raises(VaultQuotaExceeded):
            await repo.create_note(
                user_id=user.id,
                telegram_id=21003,
                title="Big",
                body="x" * (64 * 1024 + 10),  # over 64 KB free-plan cap
                tags=None,
                plan="free",
            )

    after = _counter_value(
        vault_quota_exceeded_total, tier="free", limit_type="note_size_bytes"
    )
    assert after == before + 1


async def test_delete_counter_increments(session_factory, tmp_path):
    user = _make_user(session_factory)
    before = _counter_value(vault_note_delete_total, tier="free")

    async with _session(session_factory) as s:
        repo = VaultRepository(s, tmp_path / "ws")
        note = await repo.create_note(
            user_id=user.id,
            telegram_id=21004,
            title="D",
            body="b",
            tags=None,
            plan="free",
        )
        await repo.delete_note(user.id, 21004, note.slug, plan="free")

    assert _counter_value(vault_note_delete_total, tier="free") == before + 1


# ── Phase 8B metrics — existence + labels ────────────────────────────────────

from kycai.vault.metrics import (
    vault_rag_chunks_indexed_total,
    vault_rag_context_injected_total,
    vault_rag_index_fail_total,
    vault_rag_index_latency_seconds,
    vault_search_latency_seconds,
    vault_search_result_count,
)


def test_rag_index_latency_histogram_has_tier_label():
    # Observing with a labelled tier must not raise.
    vault_rag_index_latency_seconds.labels(tier="pro").observe(0.1)


def test_rag_index_fail_counter_has_error_type_label():
    vault_rag_index_fail_total.labels(tier="pro", error_type="embedding").inc(0)
    vault_rag_index_fail_total.labels(tier="pro", error_type="other").inc(0)


def test_rag_chunks_indexed_counter():
    before = _counter_value(vault_rag_chunks_indexed_total, tier="pro")
    vault_rag_chunks_indexed_total.labels(tier="pro").inc(5)
    after = _counter_value(vault_rag_chunks_indexed_total, tier="pro")
    assert after == before + 5


def test_search_latency_histogram_has_semantic_label():
    vault_search_latency_seconds.labels(
        tier="pro", has_semantic="true"
    ).observe(0.05)
    vault_search_latency_seconds.labels(
        tier="pro", has_semantic="false"
    ).observe(0.01)


def test_search_result_count_histogram():
    vault_search_result_count.labels(tier="pro").observe(3)


def test_rag_context_injected_counter():
    before = _counter_value(vault_rag_context_injected_total, tier="pro")
    vault_rag_context_injected_total.labels(tier="pro").inc()
    after = _counter_value(vault_rag_context_injected_total, tier="pro")
    assert after == before + 1


# ── Phase 9C — RAG quality metrics ────────────────────────────────────────────

from kycai.vault.metrics import (
    vault_index_backlog_size,
    vault_search_empty_results_total,
    vault_search_top_score,
)


def test_search_empty_results_counter_has_tier_label():
    before = _counter_value(vault_search_empty_results_total, tier="pro")
    vault_search_empty_results_total.labels(tier="pro").inc()
    after = _counter_value(vault_search_empty_results_total, tier="pro")
    assert after == before + 1


def test_search_top_score_histogram_accepts_reasonable_values():
    # Post-RRF + boost scores are bounded by ~1.0 in practice. Observe a
    # value at both tails so the bucket layout is exercised.
    vault_search_top_score.labels(tier="pro").observe(0.012)
    vault_search_top_score.labels(tier="pro").observe(0.42)


def test_index_backlog_size_is_gauge_without_labels():
    # Gauge.set() accepts int or float and is not labelled — per the
    # rag_reindex_repair job's per-run snapshot semantics.
    vault_index_backlog_size.set(7)
    assert vault_index_backlog_size._value.get() == 7.0
    vault_index_backlog_size.set(0)
    assert vault_index_backlog_size._value.get() == 0.0


# ── Phase 10C: revision counters ──────────────────────────────────────────────


async def test_update_increments_revisions_created_counter(
    session_factory, tmp_path
):
    user = _make_user(session_factory)
    before = _counter_value(vault_revisions_created_total, tier="free")
    async with _session(session_factory) as s:
        repo = VaultRepository(s, tmp_path / "ws")
        note = await repo.create_note(
            user_id=user.id, telegram_id=22001, title="R", body="v1",
            tags=None, plan="free",
        )
        await repo.update_note(
            user_id=user.id, telegram_id=22001, identifier=note.slug,
            new_body="v2", expected_revision=1, plan="free",
        )
    after = _counter_value(vault_revisions_created_total, tier="free")
    assert after == before + 1


async def test_prune_increments_pruned_counter(session_factory, tmp_path):
    """Free tier + 7 updates → 2 prune events as cap=5 is breached twice."""
    user = _make_user(session_factory)
    before = _counter_value(vault_revisions_pruned_total, tier="free")
    async with _session(session_factory) as s:
        repo = VaultRepository(s, tmp_path / "ws")
        note = await repo.create_note(
            user_id=user.id, telegram_id=22002, title="P", body="v1",
            tags=None, plan="free",
        )
        for i in range(2, 9):  # 7 updates
            await repo.update_note(
                user_id=user.id, telegram_id=22002, identifier=note.slug,
                new_body=f"v{i}", expected_revision=i - 1, plan="free",
            )
    after = _counter_value(vault_revisions_pruned_total, tier="free")
    # Cap=5, 7 snapshots produced → 2 must be pruned.
    assert after == before + 2


async def test_rollback_increments_counter(session_factory, tmp_path):
    user = _make_user(session_factory)
    before = _counter_value(vault_rollbacks_total, tier="pro")
    async with _session(session_factory) as s:
        repo = VaultRepository(s, tmp_path / "ws")
        note = await repo.create_note(
            user_id=user.id, telegram_id=22003, title="Ro", body="v1",
            tags=None, plan="pro",
        )
        await repo.update_note(
            user_id=user.id, telegram_id=22003, identifier=note.slug,
            new_body="v2", expected_revision=1, plan="pro",
        )
        await repo.rollback_to_revision(
            user_id=user.id, telegram_id=22003, identifier=note.slug,
            revision_num=1, plan="pro",
        )
    after = _counter_value(vault_rollbacks_total, tier="pro")
    assert after == before + 1
