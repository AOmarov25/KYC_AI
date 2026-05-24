"""Telegram /note handler tests — Phase 8A commit 7 (new / list / open).

The repository behavior is exercised separately in test_vault_repository;
these tests focus on:
* subcommand dispatch + argument parsing
* help-text fallback for unknown subcommand / missing args
* rate-limit allow/deny path
* graceful error surfacing
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram.filters import CommandObject

from kycai.telegram.note_commands import (
    _send_chunked,
    _split_title_and_body,
    create_note_router,
    handle_note,
)


# ── micro helpers ─────────────────────────────────────────────────────────────


def _make_message(from_id: int = 4242) -> MagicMock:
    msg = MagicMock()
    msg.answer = AsyncMock()
    msg.from_user = SimpleNamespace(id=from_id)
    return msg


def _fake_session_factory(session_mock):
    @asynccontextmanager
    async def factory():
        yield session_mock

    return factory


def _fake_settings(tmp_path) -> SimpleNamespace:
    return SimpleNamespace(workspace_root=str(tmp_path))


# ── subcommand parsing ────────────────────────────────────────────────────────


def test_split_title_and_body_single_line():
    assert _split_title_and_body("Hello world") == ("Hello world", "")


def test_split_title_and_body_multiline():
    assert _split_title_and_body("Title\nBody line 1\nBody line 2") == (
        "Title",
        "Body line 1\nBody line 2",
    )


def test_split_title_and_body_empty():
    assert _split_title_and_body("") == ("", "")


# ── dispatch ──────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_dispatch_no_args_shows_help(tmp_path):
    msg = _make_message()
    cmd = CommandObject(command="note", args=None)
    await handle_note(
        msg,
        cmd,
        session_factory=_fake_session_factory(MagicMock()),
        redis=AsyncMock(),
        settings=_fake_settings(tmp_path),
    )
    msg.answer.assert_awaited_once()
    said = msg.answer.await_args.args[0]
    assert "/note new" in said


@pytest.mark.asyncio
async def test_dispatch_unknown_subcommand_shows_help(tmp_path):
    msg = _make_message()
    cmd = CommandObject(command="note", args="nonsense")
    await handle_note(
        msg,
        cmd,
        session_factory=_fake_session_factory(MagicMock()),
        redis=AsyncMock(),
        settings=_fake_settings(tmp_path),
    )
    said = msg.answer.await_args.args[0]
    assert "/note new" in said


@pytest.mark.asyncio
async def test_backlinks_missing_identifier_prompts(tmp_path):
    msg = _make_message()
    cmd = CommandObject(command="note", args="backlinks")
    await handle_note(
        msg,
        cmd,
        session_factory=_fake_session_factory(MagicMock()),
        redis=AsyncMock(),
        settings=_fake_settings(tmp_path),
    )
    said = msg.answer.await_args.args[0]
    assert "backlinks" in said


@pytest.mark.asyncio
async def test_broken_rejects_non_integer_page(tmp_path):
    msg = _make_message()
    cmd = CommandObject(command="note", args="broken nope")
    await handle_note(
        msg,
        cmd,
        session_factory=_fake_session_factory(MagicMock()),
        redis=AsyncMock(),
        settings=_fake_settings(tmp_path),
    )
    said = msg.answer.await_args.args[0]
    assert "Неверный номер страницы" in said


@pytest.mark.asyncio
async def test_new_without_title_prompts(tmp_path):
    msg = _make_message()
    cmd = CommandObject(command="note", args="new")
    await handle_note(
        msg,
        cmd,
        session_factory=_fake_session_factory(MagicMock()),
        redis=AsyncMock(),
        settings=_fake_settings(tmp_path),
    )
    said = msg.answer.await_args.args[0]
    assert "заголовок" in said.lower()


# ── unknown-user path ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_list_when_user_unknown_advises_start(tmp_path, monkeypatch):
    msg = _make_message()
    session = MagicMock()

    # Mock session.execute to return no user_id.
    exec_result = MagicMock()
    exec_result.scalar_one_or_none.return_value = None
    session.execute = AsyncMock(return_value=exec_result)

    cmd = CommandObject(command="note", args="list")
    await handle_note(
        msg,
        cmd,
        session_factory=_fake_session_factory(session),
        redis=AsyncMock(),
        settings=_fake_settings(tmp_path),
    )
    said = msg.answer.await_args.args[0]
    assert "/start" in said


# ── rate limit ────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_rate_limit_denied_on_new(tmp_path, monkeypatch):
    """If the daily counter says deny, /note new must NOT create anything."""
    import kycai.telegram.note_commands as nc

    # Make get_user_plan return free.
    async def fake_plan(*a, **kw):
        return "free"

    monkeypatch.setattr(nc, "get_user_plan", fake_plan)

    # Make the redis counter return a value above the free limit (100).
    redis = AsyncMock()
    redis.incr = AsyncMock(return_value=101)
    redis.expire = AsyncMock()
    redis.decr = AsyncMock()

    # user_id lookup returns a fake UUID.
    import uuid as _uuid

    session = MagicMock()
    exec_result = MagicMock()
    exec_result.scalar_one_or_none.return_value = _uuid.uuid4()
    session.execute = AsyncMock(return_value=exec_result)

    # If the handler ever reaches the repo, the test should fail — patch the
    # constructor to blow up loudly.
    def boom(*a, **kw):
        raise AssertionError("VaultRepository must not be instantiated when rate-limited")

    monkeypatch.setattr(nc, "_build_repository", boom)

    msg = _make_message()
    cmd = CommandObject(command="note", args="new Morning thoughts")
    await handle_note(
        msg,
        cmd,
        session_factory=_fake_session_factory(session),
        redis=redis,
        settings=_fake_settings(tmp_path),
    )
    said = msg.answer.await_args.args[0]
    assert "лимит" in said.lower()


# ── router wiring ─────────────────────────────────────────────────────────────


def test_router_registers_note_command_and_callback():
    router = create_note_router()
    assert len(router.message.handlers) == 1
    # part-2 delete confirm uses a callback_query handler for the inline keyboard.
    assert len(router.callback_query.handlers) == 1


# ── edit ──────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_edit_missing_identifier_prompts(tmp_path):
    msg = _make_message()
    cmd = CommandObject(command="note", args="edit")
    await handle_note(
        msg,
        cmd,
        session_factory=_fake_session_factory(MagicMock()),
        redis=AsyncMock(),
        settings=_fake_settings(tmp_path),
    )
    said = msg.answer.await_args.args[0]
    assert "slug" in said.lower() or "id" in said.lower()


@pytest.mark.asyncio
async def test_edit_missing_body_warns(tmp_path, monkeypatch):
    msg = _make_message()
    # Identifier present but no body after newline.
    cmd = CommandObject(command="note", args="edit my-slug")
    await handle_note(
        msg,
        cmd,
        session_factory=_fake_session_factory(MagicMock()),
        redis=AsyncMock(),
        settings=_fake_settings(tmp_path),
    )
    said = msg.answer.await_args.args[0]
    assert "пуст" in said.lower() or "следующей" in said.lower()


# ── delete ────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_delete_missing_identifier_prompts(tmp_path):
    msg = _make_message()
    cmd = CommandObject(command="note", args="delete")
    await handle_note(
        msg,
        cmd,
        session_factory=_fake_session_factory(MagicMock()),
        redis=AsyncMock(),
        settings=_fake_settings(tmp_path),
    )
    said = msg.answer.await_args.args[0]
    assert "delete" in said.lower()


@pytest.mark.asyncio
async def test_delete_callback_cancel_edits_message():
    from kycai.telegram.note_commands import handle_delete_callback

    cb = MagicMock()
    cb.data = "note:cancel"
    cb.from_user = SimpleNamespace(id=1)
    cb.answer = AsyncMock()
    cb.message = MagicMock()
    cb.message.edit_text = AsyncMock()

    await handle_delete_callback(
        cb,
        session_factory=_fake_session_factory(MagicMock()),
        redis=AsyncMock(),
        settings=SimpleNamespace(workspace_root="/tmp"),
    )
    cb.answer.assert_awaited_once()
    cb.message.edit_text.assert_awaited_once()
    assert "отмен" in cb.message.edit_text.await_args.args[0].lower()


# ── rename / tags / search ────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_rename_missing_args_prompts(tmp_path):
    msg = _make_message()
    cmd = CommandObject(command="note", args="rename my-slug")  # no new title
    await handle_note(
        msg,
        cmd,
        session_factory=_fake_session_factory(MagicMock()),
        redis=AsyncMock(),
        settings=_fake_settings(tmp_path),
    )
    said = msg.answer.await_args.args[0]
    assert "rename" in said.lower()


@pytest.mark.asyncio
async def test_tags_bad_op_rejected(tmp_path):
    msg = _make_message()
    cmd = CommandObject(command="note", args="tags my-slug blorp topic")
    await handle_note(
        msg,
        cmd,
        session_factory=_fake_session_factory(MagicMock()),
        redis=AsyncMock(),
        settings=_fake_settings(tmp_path),
    )
    said = msg.answer.await_args.args[0]
    assert "add" in said.lower() and "remove" in said.lower()


@pytest.mark.asyncio
async def test_search_no_args_prompts(tmp_path):
    msg = _make_message()
    cmd = CommandObject(command="note", args="search")
    await handle_note(
        msg,
        cmd,
        session_factory=_fake_session_factory(MagicMock()),
        redis=AsyncMock(),
        settings=_fake_settings(tmp_path),
    )
    said = msg.answer.await_args.args[0]
    assert "search" in said.lower()


@pytest.mark.asyncio
async def test_search_not_found_reports_empty(tmp_path, monkeypatch):
    """Happy path-ish: user is known, search returns nothing → user-friendly msg."""
    import kycai.telegram.note_commands as nc
    import uuid as _uuid

    async def fake_plan(*a, **kw):
        return "free"

    monkeypatch.setattr(nc, "get_user_plan", fake_plan)

    session = MagicMock()
    exec_result = MagicMock()
    exec_result.scalar_one_or_none.return_value = _uuid.uuid4()
    session.execute = AsyncMock(return_value=exec_result)

    class StubRepo:
        async def search_keyword(self, *a, **kw):
            return []

    monkeypatch.setattr(nc, "_build_repository", lambda *a, **kw: StubRepo())

    msg = _make_message()
    cmd = CommandObject(command="note", args="search zebra-unicorn")
    await handle_note(
        msg,
        cmd,
        session_factory=_fake_session_factory(session),
        redis=AsyncMock(),
        settings=_fake_settings(tmp_path),
    )
    said = msg.answer.await_args.args[0]
    assert "zebra-unicorn" in said
    assert "не найдено" in said.lower()


@pytest.mark.asyncio
async def test_search_pro_uses_hybrid_and_shows_snippets(tmp_path, monkeypatch):
    """Pro tier must hit hybrid_search and render chunk snippets + heading path."""
    import uuid as _uuid

    import kycai.telegram.note_commands as nc
    from kycai.vault.search import SearchResult

    async def fake_plan(*a, **kw):
        return "pro"

    monkeypatch.setattr(nc, "get_user_plan", fake_plan)

    session = MagicMock()
    exec_result = MagicMock()
    exec_result.scalar_one_or_none.return_value = _uuid.uuid4()
    session.execute = AsyncMock(return_value=exec_result)

    sr = SearchResult(
        note_id=_uuid.uuid4(),
        note_title="Q2 Budget",
        note_slug="q2-budget",
        note_tags=["finance"],
        chunk_id=_uuid.uuid4(),
        chunk_content="Allocate $50k for engineering infrastructure",
        heading_path=["Planning", "Q2"],
        score=0.8,
    )
    fake_search = AsyncMock(return_value=[sr])
    monkeypatch.setattr(nc, "hybrid_search", fake_search)

    msg = _make_message()
    cmd = CommandObject(command="note", args="search engineering budget")
    await handle_note(
        msg,
        cmd,
        session_factory=_fake_session_factory(session),
        redis=AsyncMock(),
        settings=_fake_settings(tmp_path),
    )

    fake_search.assert_awaited_once()
    said = msg.answer.await_args.args[0]
    assert "гибридный" in said.lower()
    assert "Q2 Budget" in said
    assert "Planning" in said
    assert "q2-budget" in said
    assert "engineering infrastructure" in said


@pytest.mark.asyncio
async def test_search_free_falls_back_to_keyword(tmp_path, monkeypatch):
    """Free tier must NOT call hybrid_search — it stays on repo.search_keyword."""
    import uuid as _uuid

    import kycai.telegram.note_commands as nc

    async def fake_plan(*a, **kw):
        return "free"

    monkeypatch.setattr(nc, "get_user_plan", fake_plan)

    session = MagicMock()
    exec_result = MagicMock()
    exec_result.scalar_one_or_none.return_value = _uuid.uuid4()
    session.execute = AsyncMock(return_value=exec_result)

    class StubRepo:
        async def search_keyword(self, *a, **kw):
            return []

    fake_hybrid = AsyncMock()
    monkeypatch.setattr(nc, "hybrid_search", fake_hybrid)
    monkeypatch.setattr(nc, "_build_repository", lambda *a, **kw: StubRepo())

    msg = _make_message()
    cmd = CommandObject(command="note", args="search anything")
    await handle_note(
        msg,
        cmd,
        session_factory=_fake_session_factory(session),
        redis=AsyncMock(),
        settings=_fake_settings(tmp_path),
    )

    fake_hybrid.assert_not_awaited()
    said = msg.answer.await_args.args[0]
    assert "не найдено" in said.lower()


@pytest.mark.asyncio
async def test_search_pro_no_results_reports_empty(tmp_path, monkeypatch):
    import uuid as _uuid

    import kycai.telegram.note_commands as nc

    async def fake_plan(*a, **kw):
        return "pro"

    monkeypatch.setattr(nc, "get_user_plan", fake_plan)

    session = MagicMock()
    exec_result = MagicMock()
    exec_result.scalar_one_or_none.return_value = _uuid.uuid4()
    session.execute = AsyncMock(return_value=exec_result)

    monkeypatch.setattr(nc, "hybrid_search", AsyncMock(return_value=[]))

    msg = _make_message()
    cmd = CommandObject(command="note", args="search mystery")
    await handle_note(
        msg,
        cmd,
        session_factory=_fake_session_factory(session),
        redis=AsyncMock(),
        settings=_fake_settings(tmp_path),
    )
    said = msg.answer.await_args.args[0]
    assert "mystery" in said
    assert "не найдено" in said.lower()


@pytest.mark.asyncio
async def test_history_missing_identifier_prompts(tmp_path):
    msg = _make_message()
    cmd = CommandObject(command="note", args="history")
    await handle_note(
        msg,
        cmd,
        session_factory=_fake_session_factory(MagicMock()),
        redis=AsyncMock(),
        settings=_fake_settings(tmp_path),
    )
    said = msg.answer.await_args.args[0]
    assert "history" in said


@pytest.mark.asyncio
async def test_history_rejects_non_integer_rev(tmp_path):
    msg = _make_message()
    cmd = CommandObject(command="note", args="history slug abc")
    await handle_note(
        msg,
        cmd,
        session_factory=_fake_session_factory(MagicMock()),
        redis=AsyncMock(),
        settings=_fake_settings(tmp_path),
    )
    said = msg.answer.await_args.args[0]
    assert "целым" in said


@pytest.mark.asyncio
async def test_rollback_missing_args_prompts(tmp_path):
    msg = _make_message()
    cmd = CommandObject(command="note", args="rollback slug")
    await handle_note(
        msg,
        cmd,
        session_factory=_fake_session_factory(MagicMock()),
        redis=AsyncMock(),
        settings=_fake_settings(tmp_path),
    )
    said = msg.answer.await_args.args[0]
    assert "rollback" in said


@pytest.mark.asyncio
async def test_rollback_rejects_non_integer_rev(tmp_path):
    msg = _make_message()
    cmd = CommandObject(command="note", args="rollback slug abc")
    await handle_note(
        msg,
        cmd,
        session_factory=_fake_session_factory(MagicMock()),
        redis=AsyncMock(),
        settings=_fake_settings(tmp_path),
    )
    said = msg.answer.await_args.args[0]
    assert "целым" in said


@pytest.mark.asyncio
async def test_delete_callback_ignores_unrelated_data():
    from kycai.telegram.note_commands import handle_delete_callback

    cb = MagicMock()
    cb.data = "something:else"
    cb.from_user = SimpleNamespace(id=1)
    cb.answer = AsyncMock()
    cb.message = None

    await handle_delete_callback(
        cb,
        session_factory=_fake_session_factory(MagicMock()),
        redis=AsyncMock(),
        settings=SimpleNamespace(workspace_root="/tmp"),
    )
    # Only bare ack, no alert.
    cb.answer.assert_awaited_once_with()


# ── _send_chunked: prevents Telegram "message is too long" on /note list ─────


@pytest.mark.asyncio
async def test_send_chunked_short_text_single_call():
    send = AsyncMock()
    await _send_chunked(send, "hello\nworld", limit=4000)
    send.assert_awaited_once_with("hello\nworld")


@pytest.mark.asyncio
async def test_send_chunked_splits_at_line_boundaries():
    send = AsyncMock()
    # 5 lines of 100 chars each → 504 chars total (4 separators).
    lines = [("x" * 100) for _ in range(5)]
    text = "\n".join(lines)
    await _send_chunked(send, text, limit=250)
    # Each chunk must end on a line boundary and stay under the limit.
    sent = [c.args[0] for c in send.await_args_list]
    assert len(sent) >= 2
    for chunk in sent:
        assert len(chunk) <= 250
        # No chunk starts or ends with a partial '\n'-split line.
        for line in chunk.split("\n"):
            assert line == "" or line == "x" * 100
    # Re-joining must reproduce the input.
    assert "\n".join(sent) == text


@pytest.mark.asyncio
async def test_send_chunked_oversized_single_line_hard_cuts():
    send = AsyncMock()
    text = "y" * 10_000  # one line, no '\n' to split on
    await _send_chunked(send, text, limit=4000)
    sent = [c.args[0] for c in send.await_args_list]
    assert "".join(sent) == text
    assert all(len(c) <= 4000 for c in sent)


@pytest.mark.asyncio
async def test_send_chunked_exact_limit_single_call():
    send = AsyncMock()
    text = "a" * 4000
    await _send_chunked(send, text, limit=4000)
    send.assert_awaited_once_with(text)
