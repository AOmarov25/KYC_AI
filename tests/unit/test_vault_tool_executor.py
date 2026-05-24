"""Phase 8C — VaultToolExecutor unit tests.

Reuses the SQLite + AsyncSessionAdapter harness from test_vault_repository.py
to exercise tool dispatch, ACL, delete-token flow, conflict path, and the
user-isolation guarantee.
"""
from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import AsyncIterator

import pytest
from sqlalchemy import create_engine, event, text as sa_text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from kycai.db.models import User, UserPlan, UserRole


@compiles(JSONB, "sqlite")
def _sqlite_render_jsonb(type_, compiler, **kw):  # noqa: D401
    return "JSON"


from kycai.vault.tool_executor import (  # noqa: E402
    ToolExecutionError,
    VaultToolExecutor,
    _DELETE_TOKENS,
)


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

# Phase 8B — note_chunks stub (RAG indexer writes here; SQLite has no
# pgvector, so embedding is just TEXT/JSON).
_NOTE_CHUNKS_DDL = """
CREATE TABLE note_chunks (
    id BLOB PRIMARY KEY,
    note_id BLOB NOT NULL,
    user_id BLOB NOT NULL,
    chunk_index INTEGER NOT NULL,
    revision INTEGER NOT NULL,
    content TEXT NOT NULL,
    heading_path JSON NOT NULL DEFAULT '[]',
    token_count INTEGER NOT NULL,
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
        conn.execute(sa_text(_NOTE_LINKS_DDL))
        conn.execute(sa_text(_NOTE_REVISIONS_DDL))
        conn.execute(sa_text(_NOTE_CHUNKS_DDL))

    yield engine
    engine.dispose()


@pytest.fixture
def session_factory(sqlite_engine):
    return sessionmaker(bind=sqlite_engine, expire_on_commit=False)


@asynccontextmanager
async def _session(factory) -> AsyncIterator[_AsyncSessionAdapter]:
    sess = factory()
    try:
        yield _AsyncSessionAdapter(sess)
    finally:
        sess.close()


def _make_user(factory, *, plan: str = "free") -> User:
    with factory() as s:
        u = User(
            id=uuid.uuid4(),
            telegram_id=int(str(uuid.uuid4().int)[:10]),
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


@pytest.fixture
def vault_root(tmp_path) -> Path:
    return tmp_path / "workspace"


@pytest.fixture(autouse=True)
def _reset_delete_tokens():
    _DELETE_TOKENS.clear()
    yield
    _DELETE_TOKENS.clear()


# ── ACL ───────────────────────────────────────────────────────────────────────


async def test_free_plan_cannot_execute_vault_search(session_factory, vault_root):
    user = _make_user(session_factory, plan="free")
    async with _session(session_factory) as s:
        ex = VaultToolExecutor(
            session=s,
            workspace_root=vault_root,
            user_id=user.id,
            telegram_id=1111,
            plan="free",
        )
        with pytest.raises(ToolExecutionError) as ei:
            await ex.execute("vault_search", {"query": "hello"})
        assert ei.value.code == "tier_forbidden"
        assert "rag" in ei.value.details["required_features"]


async def test_unknown_tool_raises(session_factory, vault_root):
    user = _make_user(session_factory, plan="pro")
    async with _session(session_factory) as s:
        ex = VaultToolExecutor(
            session=s,
            workspace_root=vault_root,
            user_id=user.id,
            telegram_id=2222,
            plan="pro",
        )
        with pytest.raises(ToolExecutionError) as ei:
            await ex.execute("vault_blurgh", {})
        assert ei.value.code == "unknown_tool"


# ── create / get / list ───────────────────────────────────────────────────────


async def test_create_then_get_then_list_happy_path(session_factory, vault_root):
    user = _make_user(session_factory, plan="free")
    tg = 3001
    async with _session(session_factory) as s:
        ex = VaultToolExecutor(
            session=s, workspace_root=vault_root,
            user_id=user.id, telegram_id=tg, plan="free",
        )
        created = await ex.execute(
            "vault_create_note",
            {"title": "Tool Note", "body": "body one", "tags": ["t1"]},
        )
        assert created["status"] == "created"
        assert created["revision"] == 1

        got = await ex.execute("vault_get_note", {"note_id": created["slug"]})
        assert got["title"] == "Tool Note"
        assert got["body"].strip() == "body one"

        listed = await ex.execute("vault_list_notes", {"limit": 10})
        assert listed["total"] == 1
        assert listed["notes"][0]["slug"] == created["slug"]


# ── update / conflict path ────────────────────────────────────────────────────


async def test_update_happy_path(session_factory, vault_root):
    user = _make_user(session_factory, plan="free")
    tg = 4001
    async with _session(session_factory) as s:
        ex = VaultToolExecutor(
            session=s, workspace_root=vault_root,
            user_id=user.id, telegram_id=tg, plan="free",
        )
        created = await ex.execute(
            "vault_create_note",
            {"title": "Editable", "body": "v1", "tags": []},
        )
        updated = await ex.execute(
            "vault_update_note",
            {"note_id": created["slug"], "body": "v2", "expected_revision": 1},
        )
        assert updated["status"] == "updated"
        assert updated["revision"] == 2


async def test_update_stale_revision_returns_conflict_dict(session_factory, vault_root):
    user = _make_user(session_factory, plan="free")
    tg = 4002
    async with _session(session_factory) as s:
        ex = VaultToolExecutor(
            session=s, workspace_root=vault_root,
            user_id=user.id, telegram_id=tg, plan="free",
        )
        created = await ex.execute(
            "vault_create_note",
            {"title": "Conflict Target", "body": "v1", "tags": []},
        )
        # First update bumps revision to 2
        await ex.execute(
            "vault_update_note",
            {"note_id": created["slug"], "body": "v2", "expected_revision": 1},
        )
        # Stale update — expected_revision=1 but actual=2 now; user's
        # body differs from current so we surface a conflict dict for
        # the Telegram UI. Without revision history we do NOT auto-merge.
        result = await ex.execute(
            "vault_update_note",
            {"note_id": created["slug"], "body": "vX", "expected_revision": 1},
        )
        assert result["status"] == "conflict"
        assert result["expected_revision"] == 1
        assert result["actual_revision"] == 2
        assert result["user_body"] == "vX"
        assert "current_body" in result


async def test_update_stale_revision_noop_returns_merged(session_factory, vault_root):
    """User's body already matches current — auto-resolve as a no-op merge."""
    user = _make_user(session_factory, plan="free")
    tg = 4003
    async with _session(session_factory) as s:
        ex = VaultToolExecutor(
            session=s, workspace_root=vault_root,
            user_id=user.id, telegram_id=tg, plan="free",
        )
        created = await ex.execute(
            "vault_create_note",
            {"title": "NoOp Target", "body": "initial", "tags": []},
        )
        await ex.execute(
            "vault_update_note",
            {"note_id": created["slug"], "body": "changed", "expected_revision": 1},
        )
        # Stale rev but identical content → merged no-op
        got = await ex.execute("vault_get_note", {"note_id": created["slug"]})
        result = await ex.execute(
            "vault_update_note",
            {
                "note_id": created["slug"],
                "body": got["body"],  # matches current
                "expected_revision": 1,  # but stale!
            },
        )
        assert result["status"] == "merged"


# ── append ────────────────────────────────────────────────────────────────────


async def test_append_note_adds_text(session_factory, vault_root):
    user = _make_user(session_factory, plan="free")
    tg = 5001
    async with _session(session_factory) as s:
        ex = VaultToolExecutor(
            session=s, workspace_root=vault_root,
            user_id=user.id, telegram_id=tg, plan="free",
        )
        created = await ex.execute(
            "vault_create_note",
            {"title": "Log", "body": "entry 1", "tags": []},
        )
        appended = await ex.execute(
            "vault_append_note",
            {
                "note_id": created["slug"],
                "text": "entry 2",
                "expected_revision": 1,
            },
        )
        assert appended["status"] == "appended"
        assert appended["revision"] == 2

        got = await ex.execute("vault_get_note", {"note_id": created["slug"]})
        assert "entry 1" in got["body"]
        assert "entry 2" in got["body"]


# ── delete + confirm token ────────────────────────────────────────────────────


async def test_delete_one_shot(session_factory, vault_root):
    """Phase 26 — vault_delete_note is one-shot; the legacy two-step
    confirm_token flow was removed (chronic delete hallucinations)."""
    user = _make_user(session_factory, plan="free")
    tg = 6001
    async with _session(session_factory) as s:
        ex = VaultToolExecutor(
            session=s, workspace_root=vault_root,
            user_id=user.id, telegram_id=tg, plan="free",
        )
        created = await ex.execute(
            "vault_create_note",
            {"title": "Delete Me", "body": "bye", "tags": []},
        )
        result = await ex.execute(
            "vault_delete_note", {"note_id": created["slug"]}
        )
        assert result["status"] == "deleted"

        listed = await ex.execute("vault_list_notes", {"limit": 5})
        assert listed["total"] == 0


async def test_delete_accepts_legacy_confirm_token_kwarg(session_factory, vault_root):
    """The ``confirm_token`` kwarg is retained for backward compatibility
    with old LLM tool-call payloads but is now a no-op."""
    user = _make_user(session_factory, plan="free")
    tg = 6002
    async with _session(session_factory) as s:
        ex = VaultToolExecutor(
            session=s, workspace_root=vault_root,
            user_id=user.id, telegram_id=tg, plan="free",
        )
        created = await ex.execute(
            "vault_create_note",
            {"title": "Keep", "body": "stay", "tags": []},
        )
        result = await ex.execute(
            "vault_delete_note",
            {
                "note_id": created["slug"],
                "confirm_token": "ignored-by-one-shot-flow",
            },
        )
        assert result["status"] == "deleted"


# ── user isolation ────────────────────────────────────────────────────────────


async def test_user_b_cannot_access_user_a_note_via_tool(session_factory, vault_root):
    user_a = _make_user(session_factory, plan="free")
    user_b = _make_user(session_factory, plan="free")
    async with _session(session_factory) as s:
        ex_a = VaultToolExecutor(
            session=s, workspace_root=vault_root,
            user_id=user_a.id, telegram_id=7001, plan="free",
        )
        created = await ex_a.execute(
            "vault_create_note",
            {"title": "A Private", "body": "secret", "tags": []},
        )

        ex_b = VaultToolExecutor(
            session=s, workspace_root=vault_root,
            user_id=user_b.id, telegram_id=7002, plan="free",
        )
        with pytest.raises(ToolExecutionError) as ei:
            await ex_b.execute(
                "vault_get_note", {"note_id": created["slug"]}
            )
        assert ei.value.code == "not_found"

        with pytest.raises(ToolExecutionError) as ei:
            await ex_b.execute(
                "vault_update_note",
                {
                    "note_id": created["slug"],
                    "body": "tamper",
                    "expected_revision": 1,
                },
            )
        assert ei.value.code == "not_found"


# ── move note is deferred ────────────────────────────────────────────────────


async def test_move_note_moves_to_named_folder(session_factory, vault_root):
    user = _make_user(session_factory, plan="pro")
    async with _session(session_factory) as s:
        ex = VaultToolExecutor(
            session=s, workspace_root=vault_root,
            user_id=user.id, telegram_id=9001, plan="pro",
        )
        created = await ex.execute(
            "vault_create_note", {"title": "T", "body": "b", "tags": []}
        )
        result = await ex.execute(
            "vault_move_note", {"note_id": created["id"], "folder": "work"}
        )
    assert result["status"] == "moved"
    assert result["folder"] == "work"


async def test_move_note_to_inbox_via_literal(session_factory, vault_root):
    user = _make_user(session_factory, plan="pro")
    async with _session(session_factory) as s:
        ex = VaultToolExecutor(
            session=s, workspace_root=vault_root,
            user_id=user.id, telegram_id=9002, plan="pro",
        )
        created = await ex.execute(
            "vault_create_note", {"title": "T", "body": "b", "tags": []}
        )
        await ex.execute(
            "vault_move_note", {"note_id": created["id"], "folder": "work"}
        )
        result = await ex.execute(
            "vault_move_note", {"note_id": created["id"], "folder": "inbox"}
        )
    assert result["status"] == "moved"
    assert result["folder"] == "inbox"


async def test_move_note_rejects_invalid_folder(session_factory, vault_root):
    from kycai.vault.tool_executor import ToolExecutionError

    user = _make_user(session_factory, plan="pro")
    async with _session(session_factory) as s:
        ex = VaultToolExecutor(
            session=s, workspace_root=vault_root,
            user_id=user.id, telegram_id=9003, plan="pro",
        )
        created = await ex.execute(
            "vault_create_note", {"title": "T", "body": "b", "tags": []}
        )
        with pytest.raises(ToolExecutionError) as exc:
            await ex.execute(
                "vault_move_note",
                {"note_id": created["id"], "folder": "with space!"},
            )
    assert exc.value.code == "bad_folder"


async def test_move_note_increments_tier_counter(session_factory, vault_root):
    from kycai.vault.metrics import vault_note_move_total

    user = _make_user(session_factory, plan="pro")
    before = vault_note_move_total.labels(tier="pro")._value.get()

    async with _session(session_factory) as s:
        ex = VaultToolExecutor(
            session=s, workspace_root=vault_root,
            user_id=user.id, telegram_id=9005, plan="pro",
        )
        created = await ex.execute(
            "vault_create_note", {"title": "T", "body": "b", "tags": []}
        )
        await ex.execute(
            "vault_move_note", {"note_id": created["id"], "folder": "work"}
        )

    after = vault_note_move_total.labels(tier="pro")._value.get()
    assert after == before + 1


async def test_move_note_unknown_note_raises_not_found(session_factory, vault_root):
    import uuid as _uuid

    from kycai.vault.tool_executor import ToolExecutionError

    user = _make_user(session_factory, plan="pro")
    async with _session(session_factory) as s:
        ex = VaultToolExecutor(
            session=s, workspace_root=vault_root,
            user_id=user.id, telegram_id=9004, plan="pro",
        )
        with pytest.raises(ToolExecutionError) as exc:
            await ex.execute(
                "vault_move_note",
                {"note_id": str(_uuid.uuid4()), "folder": "work"},
            )
    assert exc.value.code == "not_found"


# ── Phase 10B — vault_list_backlinks + vault_find_broken_links ────────────────


async def test_list_backlinks_returns_linking_notes(session_factory, vault_root):
    user = _make_user(session_factory, plan="pro")
    async with _session(session_factory) as s:
        ex = VaultToolExecutor(
            session=s, workspace_root=vault_root,
            user_id=user.id, telegram_id=9100, plan="pro",
        )
        target = await ex.execute(
            "vault_create_note", {"title": "Target", "body": "", "tags": []}
        )
        await ex.execute(
            "vault_create_note",
            {"title": "Source", "body": "refer to [[target]]", "tags": []},
        )

        result = await ex.execute(
            "vault_list_backlinks", {"note_id": target["id"]}
        )

    assert result["status"] == "ok"
    assert result["count"] == 1
    assert result["backlinks"][0]["slug"] == "source"
    assert result["target_slug"] == "target"


async def test_list_backlinks_empty_when_no_links(session_factory, vault_root):
    user = _make_user(session_factory, plan="pro")
    async with _session(session_factory) as s:
        ex = VaultToolExecutor(
            session=s, workspace_root=vault_root,
            user_id=user.id, telegram_id=9101, plan="pro",
        )
        target = await ex.execute(
            "vault_create_note", {"title": "Lonely", "body": "", "tags": []}
        )
        result = await ex.execute(
            "vault_list_backlinks", {"note_id": target["id"]}
        )

    assert result["count"] == 0
    assert result["backlinks"] == []


async def test_list_backlinks_unknown_target_raises_not_found(
    session_factory, vault_root
):
    import uuid as _uuid

    from kycai.vault.tool_executor import ToolExecutionError

    user = _make_user(session_factory, plan="pro")
    async with _session(session_factory) as s:
        ex = VaultToolExecutor(
            session=s, workspace_root=vault_root,
            user_id=user.id, telegram_id=9102, plan="pro",
        )
        with pytest.raises(ToolExecutionError) as exc:
            await ex.execute(
                "vault_list_backlinks", {"note_id": str(_uuid.uuid4())}
            )
    assert exc.value.code == "not_found"


async def test_find_broken_links_lists_unresolved_targets(
    session_factory, vault_root
):
    user = _make_user(session_factory, plan="pro")
    async with _session(session_factory) as s:
        ex = VaultToolExecutor(
            session=s, workspace_root=vault_root,
            user_id=user.id, telegram_id=9103, plan="pro",
        )
        await ex.execute(
            "vault_create_note",
            {
                "title": "Source",
                "body": "see [[missing]] and [[also-missing]]",
                "tags": [],
            },
        )

        result = await ex.execute("vault_find_broken_links", {})

    assert result["status"] == "ok"
    assert result["count"] == 2
    targets = {item["target_slug"] for item in result["broken_links"]}
    assert targets == {"missing", "also-missing"}
    for item in result["broken_links"]:
        assert item["source_slug"] == "source"


async def test_find_broken_links_respects_limit(session_factory, vault_root):
    user = _make_user(session_factory, plan="pro")
    async with _session(session_factory) as s:
        ex = VaultToolExecutor(
            session=s, workspace_root=vault_root,
            user_id=user.id, telegram_id=9104, plan="pro",
        )
        body = " ".join(f"[[m{i}]]" for i in range(5))
        await ex.execute(
            "vault_create_note",
            {"title": "S", "body": body, "tags": []},
        )

        result = await ex.execute(
            "vault_find_broken_links", {"limit": 2}
        )

    assert result["count"] == 2


# ── Phase 10C — vault_get_revision_history + vault_rollback_revision ─────────


async def test_get_revision_history_returns_newest_first(
    session_factory, vault_root
):
    user = _make_user(session_factory, plan="pro")
    async with _session(session_factory) as s:
        ex = VaultToolExecutor(
            session=s, workspace_root=vault_root,
            user_id=user.id, telegram_id=9300, plan="pro",
        )
        created = await ex.execute(
            "vault_create_note", {"title": "H", "body": "v1", "tags": []}
        )
        note_id = created["id"]
        for i in range(2, 5):
            await ex.execute(
                "vault_update_note",
                {
                    "note_id": note_id,
                    "body": f"v{i}",
                    "expected_revision": i - 1,
                },
            )

        result = await ex.execute(
            "vault_get_revision_history", {"note_id": note_id}
        )

    assert result["status"] == "ok"
    assert result["count"] == 3
    # Newest-first: [rev_num=3, 2, 1]
    assert [r["revision_num"] for r in result["revisions"]] == [3, 2, 1]
    assert result["current_revision"] == 4


async def test_get_revision_history_unknown_note_raises_not_found(
    session_factory, vault_root
):
    import uuid as _uuid

    from kycai.vault.tool_executor import ToolExecutionError

    user = _make_user(session_factory, plan="pro")
    async with _session(session_factory) as s:
        ex = VaultToolExecutor(
            session=s, workspace_root=vault_root,
            user_id=user.id, telegram_id=9301, plan="pro",
        )
        with pytest.raises(ToolExecutionError) as exc:
            await ex.execute(
                "vault_get_revision_history",
                {"note_id": str(_uuid.uuid4())},
            )
    assert exc.value.code == "not_found"


async def test_rollback_revision_restores_body(session_factory, vault_root):
    user = _make_user(session_factory, plan="pro")
    async with _session(session_factory) as s:
        ex = VaultToolExecutor(
            session=s, workspace_root=vault_root,
            user_id=user.id, telegram_id=9302, plan="pro",
        )
        created = await ex.execute(
            "vault_create_note", {"title": "R", "body": "v1-body", "tags": []}
        )
        note_id = created["id"]
        for i in range(2, 4):
            await ex.execute(
                "vault_update_note",
                {
                    "note_id": note_id,
                    "body": f"v{i}-body",
                    "expected_revision": i - 1,
                },
            )
        # At this point: note body=v3, history has rev=1,2.
        result = await ex.execute(
            "vault_rollback_revision",
            {"note_id": note_id, "revision_num": 1},
        )

    assert result["status"] == "rolled_back"
    assert result["restored_revision"] == 1
    assert result["new_revision"] == 4


async def test_rollback_revision_missing_rev_raises_not_found(
    session_factory, vault_root
):
    from kycai.vault.tool_executor import ToolExecutionError

    user = _make_user(session_factory, plan="pro")
    async with _session(session_factory) as s:
        ex = VaultToolExecutor(
            session=s, workspace_root=vault_root,
            user_id=user.id, telegram_id=9303, plan="pro",
        )
        created = await ex.execute(
            "vault_create_note", {"title": "R", "body": "v1", "tags": []}
        )
        with pytest.raises(ToolExecutionError) as exc:
            await ex.execute(
                "vault_rollback_revision",
                {"note_id": created["id"], "revision_num": 999},
            )
    assert exc.value.code == "not_found"


async def test_rollback_revision_cross_user_rejected(
    session_factory, vault_root
):
    """User A cannot rollback User B's note via the LLM tool."""
    from kycai.vault.tool_executor import ToolExecutionError

    user_a = _make_user(session_factory, plan="pro")
    user_b = _make_user(session_factory, plan="pro")

    # User B creates + updates a note.
    async with _session(session_factory) as s:
        ex_b = VaultToolExecutor(
            session=s, workspace_root=vault_root,
            user_id=user_b.id, telegram_id=9304, plan="pro",
        )
        created_b = await ex_b.execute(
            "vault_create_note", {"title": "B", "body": "v1", "tags": []}
        )
        await ex_b.execute(
            "vault_update_note",
            {
                "note_id": created_b["id"],
                "body": "v2",
                "expected_revision": 1,
            },
        )

    # User A tries to rollback B's note.
    async with _session(session_factory) as s:
        ex_a = VaultToolExecutor(
            session=s, workspace_root=vault_root,
            user_id=user_a.id, telegram_id=9305, plan="pro",
        )
        with pytest.raises(ToolExecutionError) as exc:
            await ex_a.execute(
                "vault_rollback_revision",
                {"note_id": created_b["id"], "revision_num": 1},
            )
    # Not "permission_denied" — we collapse to not_found so A doesn't
    # learn that B's note exists.
    assert exc.value.code == "not_found"


async def test_create_note_with_wikilinks_increments_metrics(
    session_factory, vault_root
):
    from kycai.vault.metrics import vault_links_created_total

    user = _make_user(session_factory, plan="pro")
    broken_before = vault_links_created_total.labels(
        tier="pro", status="broken"
    )._value.get()

    async with _session(session_factory) as s:
        ex = VaultToolExecutor(
            session=s, workspace_root=vault_root,
            user_id=user.id, telegram_id=9200, plan="pro",
        )
        await ex.execute(
            "vault_create_note",
            {"title": "s", "body": "see [[x]] and [[y]]", "tags": []},
        )

    broken_after = vault_links_created_total.labels(
        tier="pro", status="broken"
    )._value.get()
    assert broken_after == broken_before + 2


# ── invalid arguments ────────────────────────────────────────────────────────


async def test_missing_required_arg_raises(session_factory, vault_root):
    user = _make_user(session_factory, plan="free")
    async with _session(session_factory) as s:
        ex = VaultToolExecutor(
            session=s, workspace_root=vault_root,
            user_id=user.id, telegram_id=8000, plan="free",
        )
        # create requires title + body
        with pytest.raises(ToolExecutionError) as ei:
            await ex.execute("vault_create_note", {"title": "solo"})
        assert ei.value.code == "invalid_arguments"


async def test_unknown_arg_raises_invalid(session_factory, vault_root):
    user = _make_user(session_factory, plan="free")
    async with _session(session_factory) as s:
        ex = VaultToolExecutor(
            session=s, workspace_root=vault_root,
            user_id=user.id, telegram_id=8001, plan="free",
        )
        with pytest.raises(ToolExecutionError) as ei:
            await ex.execute(
                "vault_list_notes", {"limit": 5, "unknown": "nope"}
            )
        assert ei.value.code == "invalid_arguments"
