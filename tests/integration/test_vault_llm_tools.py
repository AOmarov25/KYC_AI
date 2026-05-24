"""Phase 8C integration tests — VaultToolExecutor against live Postgres.

Opt-in via RUN_INTEGRATION=1 (shared with Phase 8A/8B e2e tests). Each
test creates its own user(s) and drops them at teardown via FK cascade,
so these are non-destructive to existing data in kycai DB.

Coverage:
* Tool executor creates/gets/updates notes end-to-end (pro tier).
* Free-tier ACL rejects vault_search.
* Stale-revision update surfaces a conflict dict.
* No-op update auto-merges.
* Delete is two-step (confirm token).
* Cross-user tool call raises not_found.
* VaultAgentContext captures conflicts in pending_conflicts.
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
from kycai.vault.agent_context import VaultAgentContext
from kycai.vault.tool_executor import ToolExecutionError, VaultToolExecutor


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
            sa_text("SELECT to_regclass('public.user_notes')")
        )
        assert result.scalar() is not None, (
            "Run alembic upgrade head before integration"
        )
    yield eng
    await eng.dispose()


@pytest_asyncio.fixture
async def session_factory(engine):
    return async_sessionmaker(
        engine, expire_on_commit=False, class_=AsyncSession
    )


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


def _fresh_tid(offset: int = 0) -> int:
    return int(datetime.now().timestamp() * 1000) % (2**31) + 980000 + offset


@pytest_asyncio.fixture
async def user_pro(session_factory):
    tid = _fresh_tid(1)
    u = await _make_user(session_factory, telegram_id=tid)
    yield u
    await _drop_user(session_factory, u)


@pytest_asyncio.fixture
async def user_free(session_factory):
    tid = _fresh_tid(2)
    u = await _make_user(session_factory, telegram_id=tid)
    yield u
    await _drop_user(session_factory, u)


@pytest_asyncio.fixture
async def user_free_other(session_factory):
    tid = _fresh_tid(3)
    u = await _make_user(session_factory, telegram_id=tid)
    yield u
    await _drop_user(session_factory, u)


# ── core flows ────────────────────────────────────────────────────────────────


async def test_integration_create_get_update_via_tool(
    session_factory, user_pro, tmp_path
):
    async with _session(session_factory) as s:
        ex = VaultToolExecutor(
            session=s,
            workspace_root=tmp_path,
            user_id=user_pro.id,
            telegram_id=user_pro.telegram_id,
            plan="pro",
        )
        created = await ex.execute(
            "vault_create_note",
            {
                "title": "Integration Note",
                "body": "# Heading\n\nHello, world.",
                "tags": ["phase8c"],
            },
        )
        assert created["status"] == "created"
        slug = created["slug"]

        got = await ex.execute("vault_get_note", {"note_id": slug})
        assert got["title"] == "Integration Note"
        assert got["revision"] == 1

        updated = await ex.execute(
            "vault_update_note",
            {
                "note_id": slug,
                "body": "# Heading\n\nHello again.",
                "expected_revision": 1,
            },
        )
        assert updated["status"] == "updated"
        assert updated["revision"] == 2


async def test_integration_free_tier_cannot_call_search(
    session_factory, user_free, tmp_path
):
    async with _session(session_factory) as s:
        ex = VaultToolExecutor(
            session=s,
            workspace_root=tmp_path,
            user_id=user_free.id,
            telegram_id=user_free.telegram_id,
            plan="free",
        )
        with pytest.raises(ToolExecutionError) as ei:
            await ex.execute("vault_search", {"query": "anything"})
        assert ei.value.code == "tier_forbidden"


async def test_integration_stale_revision_returns_conflict(
    session_factory, user_pro, tmp_path
):
    async with _session(session_factory) as s:
        ex = VaultToolExecutor(
            session=s,
            workspace_root=tmp_path,
            user_id=user_pro.id,
            telegram_id=user_pro.telegram_id,
            plan="pro",
        )
        created = await ex.execute(
            "vault_create_note",
            {"title": "Race Note", "body": "v1", "tags": []},
        )
        slug = created["slug"]
        await ex.execute(
            "vault_update_note",
            {"note_id": slug, "body": "v2", "expected_revision": 1},
        )
        # Stale update with differing body → conflict dict (no auto-merge
        # in MVP without revision history).
        result = await ex.execute(
            "vault_update_note",
            {"note_id": slug, "body": "vX", "expected_revision": 1},
        )
        assert result["status"] == "conflict"
        assert result["user_body"] == "vX"


async def test_integration_noop_stale_update_auto_merges(
    session_factory, user_pro, tmp_path
):
    async with _session(session_factory) as s:
        ex = VaultToolExecutor(
            session=s,
            workspace_root=tmp_path,
            user_id=user_pro.id,
            telegram_id=user_pro.telegram_id,
            plan="pro",
        )
        created = await ex.execute(
            "vault_create_note",
            {"title": "Noop Race", "body": "body A", "tags": []},
        )
        slug = created["slug"]
        await ex.execute(
            "vault_update_note",
            {"note_id": slug, "body": "body B", "expected_revision": 1},
        )
        # Get current body, then retry update at stale rev with same body
        got = await ex.execute("vault_get_note", {"note_id": slug})
        result = await ex.execute(
            "vault_update_note",
            {
                "note_id": slug,
                "body": got["body"],
                "expected_revision": 1,
            },
        )
        assert result["status"] == "merged"


async def test_integration_delete_two_step(
    session_factory, user_free, tmp_path
):
    async with _session(session_factory) as s:
        ex = VaultToolExecutor(
            session=s,
            workspace_root=tmp_path,
            user_id=user_free.id,
            telegram_id=user_free.telegram_id,
            plan="free",
        )
        created = await ex.execute(
            "vault_create_note",
            {"title": "Goodbye", "body": "see ya", "tags": []},
        )
        slug = created["slug"]
        # First call returns a token, does NOT delete
        first = await ex.execute(
            "vault_delete_note", {"note_id": slug}
        )
        assert first["status"] == "needs_confirmation"

        listed_before = await ex.execute("vault_list_notes", {"limit": 5})
        assert listed_before["total"] == 1

        second = await ex.execute(
            "vault_delete_note",
            {"note_id": slug, "confirm_token": first["confirm_token"]},
        )
        assert second["status"] == "deleted"

        listed_after = await ex.execute("vault_list_notes", {"limit": 5})
        assert listed_after["total"] == 0


async def test_integration_cross_user_tool_call_denied(
    session_factory, user_free, user_free_other, tmp_path
):
    # User A creates a note
    async with _session(session_factory) as s:
        ex_a = VaultToolExecutor(
            session=s,
            workspace_root=tmp_path,
            user_id=user_free.id,
            telegram_id=user_free.telegram_id,
            plan="free",
        )
        created = await ex_a.execute(
            "vault_create_note",
            {"title": "A Private", "body": "top secret", "tags": []},
        )
        slug = created["slug"]

    # User B tries to read/update it via tool → not_found
    async with _session(session_factory) as s:
        ex_b = VaultToolExecutor(
            session=s,
            workspace_root=tmp_path,
            user_id=user_free_other.id,
            telegram_id=user_free_other.telegram_id,
            plan="free",
        )
        with pytest.raises(ToolExecutionError) as ei:
            await ex_b.execute("vault_get_note", {"note_id": slug})
        assert ei.value.code == "not_found"

        with pytest.raises(ToolExecutionError) as ei:
            await ex_b.execute(
                "vault_update_note",
                {
                    "note_id": slug,
                    "body": "tamper",
                    "expected_revision": 1,
                },
            )
        assert ei.value.code == "not_found"


# ── VaultAgentContext wiring ──────────────────────────────────────────────────


async def test_integration_agent_context_captures_conflict(
    session_factory, user_pro, tmp_path
):
    # Simulate the Telegram bot flow: the agent context brokers the
    # executor and accumulates pending conflicts for the UI layer.
    ctx = VaultAgentContext(
        session_factory=lambda: session_factory(),
        workspace_root=tmp_path,
        user_uuid=user_pro.id,
        telegram_id=user_pro.telegram_id,
        plan="pro",
    )
    created = await ctx.execute(
        "vault_create_note",
        {"title": "Ctx Race", "body": "v1", "tags": []},
    )
    slug = created["slug"]
    await ctx.execute(
        "vault_update_note",
        {"note_id": slug, "body": "v2", "expected_revision": 1},
    )
    # Stale update with divergent body → conflict captured
    await ctx.execute(
        "vault_update_note",
        {"note_id": slug, "body": "v99", "expected_revision": 1},
    )
    assert len(ctx.pending_conflicts) == 1
    conflict = ctx.pending_conflicts[0]
    assert conflict["expected_revision"] == 1
    assert conflict["actual_revision"] == 2
    assert conflict["user_body"] == "v99"


async def test_integration_agent_context_acl_error_structured(
    session_factory, user_free, tmp_path
):
    ctx = VaultAgentContext(
        session_factory=lambda: session_factory(),
        workspace_root=tmp_path,
        user_uuid=user_free.id,
        telegram_id=user_free.telegram_id,
        plan="free",
    )
    result = await ctx.execute("vault_search", {"query": "x"})
    # Should NOT raise — agent context catches ToolExecutionError
    assert result["error"] == "tier_forbidden"
    assert "rag" in result["details"]["required_features"]
