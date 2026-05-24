"""Unit tests for the Phase 16 multi-chat feature.

Schema-touching helpers (repository CRUD, FTS recall) need Postgres
and pgvector — those are covered by the live smoke we run after
deploy. Here we test the deterministic non-DB bits:

* Plan flags — ``get_chats_max`` per tier.
* JSON-fence stripper for the title / summary helpers.
* Title fallback when the model returns junk.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from kycai.chats import llm_helpers
from kycai.config.plans import get_chats_max


# ── plan flag ──────────────────────────────────────────────────────────────


def test_chats_max_per_tier_matches_spec() -> None:
    assert get_chats_max("free") == 10
    assert get_chats_max("pro") == 50
    assert get_chats_max("enterprise") == 100
    assert get_chats_max("admin") == -1


def test_chats_max_unknown_falls_back_to_default() -> None:
    # Unknown plan → DEFAULT_PLAN (free) → 10.
    assert get_chats_max("totally-not-a-plan") == 10


# ── JSON fence stripper ──────────────────────────────────────────────────


def test_strip_fence_handles_json_marker() -> None:
    assert llm_helpers._strip_fence("```json\n{\"a\":1}\n```") == '{"a":1}'


def test_strip_fence_passes_through_plain_json() -> None:
    assert llm_helpers._strip_fence('{"x": true}') == '{"x": true}'


def test_strip_fence_strips_whitespace() -> None:
    assert llm_helpers._strip_fence("   hi   ") == "hi"


# ── auto_title fallback paths ─────────────────────────────────────────────


@pytest.mark.asyncio
async def test_auto_title_returns_untitled_on_empty_messages() -> None:
    out = await llm_helpers.auto_title(
        messages=[], user_id="tg:1", api_key=None,
    )
    assert out == "Untitled"


@pytest.mark.asyncio
async def test_auto_title_returns_untitled_on_model_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(llm_helpers, "_json_call", fake)
    out = await llm_helpers.auto_title(
        messages=[{"role": "user", "content": "hi"}],
        user_id="tg:1", api_key=None,
    )
    assert out == "Untitled"


@pytest.mark.asyncio
async def test_auto_title_strips_quotes_and_trailing_punct(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake(*a, **k):
        return {"title": '"О чём этот чат..."'}

    monkeypatch.setattr(llm_helpers, "_json_call", fake)
    out = await llm_helpers.auto_title(
        messages=[{"role": "user", "content": "hi"}],
        user_id="tg:1", api_key=None,
    )
    assert "\"" not in out
    assert not out.endswith(".")
    assert "О чём этот чат" in out


@pytest.mark.asyncio
async def test_auto_title_empty_string_falls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake(*a, **k):
        return {"title": "   "}

    monkeypatch.setattr(llm_helpers, "_json_call", fake)
    out = await llm_helpers.auto_title(
        messages=[{"role": "user", "content": "hi"}],
        user_id="tg:1", api_key=None,
    )
    assert out == "Untitled"


# ── summarise_for_switch ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_summarise_returns_empty_for_empty_input() -> None:
    out = await llm_helpers.summarise_for_switch(
        messages=[], user_id="tg:1", api_key=None,
    )
    assert out == ""


@pytest.mark.asyncio
async def test_summarise_returns_empty_on_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake(*a, **k):
        raise RuntimeError("model down")

    monkeypatch.setattr(llm_helpers, "_json_call", fake)
    out = await llm_helpers.summarise_for_switch(
        messages=[{"role": "user", "content": "anything"}],
        user_id="tg:1", api_key=None,
    )
    assert out == ""


@pytest.mark.asyncio
async def test_summarise_caps_at_600_chars(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake(*a, **k):
        return {"summary": "x" * 5000}

    monkeypatch.setattr(llm_helpers, "_json_call", fake)
    out = await llm_helpers.summarise_for_switch(
        messages=[{"role": "user", "content": "hi"}],
        user_id="tg:1", api_key=None,
    )
    assert len(out) <= 600


# ── tool definition ──────────────────────────────────────────────────────


def test_chat_recall_tool_in_get_all_tools() -> None:
    from kycai.agents.tool_definitions import get_all_tools

    names = [t["function"]["name"] for t in get_all_tools()]
    assert "chat_recall" in names


def test_chat_recall_executor_registered() -> None:
    from kycai.agents.tool_executor import TOOL_EXECUTORS

    assert "chat_recall" in TOOL_EXECUTORS


# ── chat_recall executor invalid-args branches ────────────────────────────


@pytest.mark.asyncio
async def test_chat_recall_executor_requires_session_factory() -> None:
    from kycai.agents.tool_executor import execute_chat_recall

    out = await execute_chat_recall(
        {"query": "x"}, user_id="tg:1", redis=None,
        session_factory=None,
    )
    assert out["error"] == "service_unavailable"


@pytest.mark.asyncio
async def test_chat_recall_executor_rejects_non_tg_user() -> None:
    from kycai.agents.tool_executor import execute_chat_recall

    out = await execute_chat_recall(
        {"query": "x"}, user_id="api:abc", redis=None,
        session_factory=lambda: None,
    )
    assert out["error"] == "invalid_arguments"


@pytest.mark.asyncio
async def test_chat_recall_executor_rejects_empty_query() -> None:
    from kycai.agents.tool_executor import execute_chat_recall

    out = await execute_chat_recall(
        {"query": ""}, user_id="tg:1", redis=None,
        session_factory=lambda: None,
    )
    assert out["error"] == "invalid_arguments"


# ── maybe_auto_title_active gates ────────────────────────────────────────


def _build_factory_and_recorder(chat_obj):
    """Return ``(session_factory, recorder)`` for the helper.

    ``recorder`` is a dict that captures whether ``rename_chat`` and
    ``commit`` were invoked, so individual tests can assert on the
    side effects without wiring up a real DB.
    """
    from contextlib import asynccontextmanager

    recorder = {"renamed": None, "committed": False}

    class _FakeSession:
        async def commit(self):
            recorder["committed"] = True

    @asynccontextmanager
    async def factory():
        yield _FakeSession()

    return factory, recorder


def _patch_helper_deps(monkeypatch, *, chat_obj, title="Тема разговора"):
    """Patch every late-import target inside maybe_auto_title_active.

    Returns the recorder dict so the test can inspect rename calls.
    """
    from kycai.chats import repository as repo_mod
    from kycai.llm import tenancy as tenancy_mod
    from kycai.profile import service as profile_mod

    factory, recorder = _build_factory_and_recorder(chat_obj)

    async def fake_get_or_create_active(session, tid, *, plan):
        return chat_obj

    async def fake_load_recent(session, chat_id, *, limit):
        return [{"role": "user", "content": "про LiteLLM"}]

    async def fake_rename_chat(session, tid, chat_id, new_title):
        recorder["renamed"] = (tid, chat_id, new_title)

    async def fake_get_or_create_user(session, tid):
        return object()

    async def fake_get_user_key(user):
        return "sk-fake"

    async def fake_auto_title(*, messages, user_id, api_key):
        return title

    monkeypatch.setattr(repo_mod, "get_or_create_active", fake_get_or_create_active)
    monkeypatch.setattr(repo_mod, "load_recent", fake_load_recent)
    monkeypatch.setattr(repo_mod, "rename_chat", fake_rename_chat)
    monkeypatch.setattr(profile_mod, "get_or_create_user", fake_get_or_create_user)
    monkeypatch.setattr(tenancy_mod, "get_user_key", fake_get_user_key)
    monkeypatch.setattr(llm_helpers, "auto_title", fake_auto_title)
    return factory, recorder


def _make_chat(*, title=None, message_count=4, is_temporary=False):
    import uuid

    chat = type("Chat", (), {})()
    chat.id = uuid.uuid4()
    chat.title = title
    chat.message_count = message_count
    chat.is_temporary = is_temporary
    return chat


@pytest.mark.asyncio
async def test_maybe_auto_title_active_renames_when_eligible(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chat = _make_chat()
    factory, recorder = _patch_helper_deps(monkeypatch, chat_obj=chat)

    await llm_helpers.maybe_auto_title_active(
        tid=42, plan="free", session_factory=factory,
    )

    assert recorder["renamed"] == (42, chat.id, "Тема разговора")
    assert recorder["committed"] is True


@pytest.mark.asyncio
async def test_maybe_auto_title_active_skips_temporary_chats(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chat = _make_chat(is_temporary=True)
    factory, recorder = _patch_helper_deps(monkeypatch, chat_obj=chat)

    await llm_helpers.maybe_auto_title_active(
        tid=42, plan="free", session_factory=factory,
    )

    assert recorder["renamed"] is None


@pytest.mark.asyncio
async def test_maybe_auto_title_active_skips_already_titled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chat = _make_chat(title="Уже названо")
    factory, recorder = _patch_helper_deps(monkeypatch, chat_obj=chat)

    await llm_helpers.maybe_auto_title_active(
        tid=42, plan="free", session_factory=factory,
    )

    assert recorder["renamed"] is None


@pytest.mark.asyncio
async def test_maybe_auto_title_active_skips_under_threshold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chat = _make_chat(message_count=3)
    factory, recorder = _patch_helper_deps(monkeypatch, chat_obj=chat)

    await llm_helpers.maybe_auto_title_active(
        tid=42, plan="free", session_factory=factory,
    )

    assert recorder["renamed"] is None


@pytest.mark.asyncio
async def test_maybe_auto_title_active_no_session_factory_is_noop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # No exception, no setup — guarded by early-return.
    await llm_helpers.maybe_auto_title_active(
        tid=42, plan="free", session_factory=None,
    )


@pytest.mark.asyncio
async def test_maybe_auto_title_active_skips_untitled_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chat = _make_chat()
    factory, recorder = _patch_helper_deps(
        monkeypatch, chat_obj=chat, title="Untitled",
    )

    await llm_helpers.maybe_auto_title_active(
        tid=42, plan="free", session_factory=factory,
    )

    assert recorder["renamed"] is None


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
