"""Phase 8C — VaultAgentContext wiring tests.

Verifies that the context bridges correctly between the agent loop and
the tool executor: tool list filters by plan, errors serialise to JSON,
and the metric counter gets the right labels.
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


from kycai.vault.agent_context import VaultAgentContext  # noqa: E402
from kycai.vault.metrics import vault_tool_call_total  # noqa: E402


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
    yield engine
    engine.dispose()


@pytest.fixture
def session_factory_sync(sqlite_engine):
    return sessionmaker(bind=sqlite_engine, expire_on_commit=False)


@pytest.fixture
def async_session_factory(session_factory_sync):
    @asynccontextmanager
    async def factory() -> AsyncIterator[_AsyncSessionAdapter]:
        sess = session_factory_sync()
        try:
            yield _AsyncSessionAdapter(sess)
        finally:
            sess.close()

    return factory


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


def test_get_tools_free_excludes_search(
    async_session_factory, session_factory_sync, tmp_path,
):
    user = _make_user(session_factory_sync, plan="free")
    ctx = VaultAgentContext(
        session_factory=async_session_factory,
        workspace_root=tmp_path / "ws",
        user_uuid=user.id,
        telegram_id=1111,
        plan="free",
    )
    names = {t["function"]["name"] for t in ctx.get_tools()}
    assert "vault_create_note" in names
    assert "vault_search" not in names


def test_get_tools_pro_includes_search(
    async_session_factory, session_factory_sync, tmp_path,
):
    user = _make_user(session_factory_sync, plan="pro")
    ctx = VaultAgentContext(
        session_factory=async_session_factory,
        workspace_root=tmp_path / "ws",
        user_uuid=user.id,
        telegram_id=2222,
        plan="pro",
    )
    names = {t["function"]["name"] for t in ctx.get_tools()}
    assert "vault_search" in names


async def test_execute_returns_structured_error_on_acl_deny(
    async_session_factory, session_factory_sync, tmp_path,
):
    user = _make_user(session_factory_sync, plan="free")
    ctx = VaultAgentContext(
        session_factory=async_session_factory,
        workspace_root=tmp_path / "ws",
        user_uuid=user.id,
        telegram_id=3333,
        plan="free",
    )
    result = await ctx.execute("vault_search", {"query": "hi"})
    assert result["error"] == "tier_forbidden"
    assert "rag" in result["details"]["required_features"]


async def test_execute_create_and_list_round_trip(
    async_session_factory, session_factory_sync, tmp_path,
):
    user = _make_user(session_factory_sync, plan="free")
    ctx = VaultAgentContext(
        session_factory=async_session_factory,
        workspace_root=tmp_path / "ws",
        user_uuid=user.id,
        telegram_id=4444,
        plan="free",
    )
    created = await ctx.execute(
        "vault_create_note",
        {"title": "Agent Context Test", "body": "hi", "tags": []},
    )
    assert created["status"] == "created"

    listed = await ctx.execute("vault_list_notes", {"limit": 5})
    assert listed["total"] == 1


async def test_execute_metric_incremented(
    async_session_factory, session_factory_sync, tmp_path,
):
    user = _make_user(session_factory_sync, plan="free")
    ctx = VaultAgentContext(
        session_factory=async_session_factory,
        workspace_root=tmp_path / "ws",
        user_uuid=user.id,
        telegram_id=5555,
        plan="free",
    )
    before = vault_tool_call_total.labels(
        tool="vault_search", tier="free", status="error:tier_forbidden"
    )._value.get()
    await ctx.execute("vault_search", {"query": "x"})
    after = vault_tool_call_total.labels(
        tool="vault_search", tier="free", status="error:tier_forbidden"
    )._value.get()
    assert after == before + 1
