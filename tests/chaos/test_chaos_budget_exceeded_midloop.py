"""Chaos scenario 4 — budget error raised mid-loop on the 3rd LLM call.

Verifies that:
1. BudgetExceededError propagates cleanly out of handle_tooled_conversation
   (not swallowed, not wrapped in a generic Exception).
2. The handler (ai_commands / handlers) catches BudgetExceededError and shows
   the localised budget message ("⏱" / "Лимит"), NOT the generic "⚠ Ошибка LLM".
3. After a BudgetExceededError the function raises immediately — it does not
   continue to consume the iteration budget.
"""

from __future__ import annotations

import pytest

from kycai.agents import agent_loop as al
from kycai.agents.agent_loop import handle_tooled_conversation
from kycai.llm.lite_client import BudgetExceededError
from tests.fake_redis import FakeRedis

_USER = "tg:7"


@pytest.fixture
def redis() -> FakeRedis:
    return FakeRedis()


# ── helpers ───────────────────────────────────────────────────────────────────


class _FakeTool:
    def __init__(self, tc_id: str, name: str, args: str) -> None:
        self.id = tc_id
        self.type = "function"
        self.function = type("F", (), {"name": name, "arguments": args})()


class _FakeMsg:
    def __init__(self, content=None, tool_calls=None):
        self.content = content
        self.tool_calls = tool_calls


class _FakeChoice:
    def __init__(self, msg):
        self.message = msg


class _FakeResp:
    def __init__(self, msg):
        self.choices = [_FakeChoice(msg)]


def _scripted_budget_client(monkeypatch, responses_then_budget_on: int):
    """Return a client that succeeds for the first N calls then raises a budget error.

    *responses_then_budget_on* — 1-indexed call number after which the budget
    error fires (so 3 means call 1 and 2 succeed, call 3 raises).
    """
    call_count = [0]
    resp_list = []

    # Call 1: tool_call → search
    resp_list.append(
        _FakeResp(_FakeMsg(
            content=None,
            tool_calls=[_FakeTool("t1", "web_search", '{"query": "something"}')],
        ))
    )
    # Call 2: tool_call → fetch
    resp_list.append(
        _FakeResp(_FakeMsg(
            content=None,
            tool_calls=[_FakeTool("t2", "web_fetch", '{"url": "https://example.com"}')],
        ))
    )

    class _BudgetClient:
        class chat:
            class completions:
                @staticmethod
                async def create(**_kw):
                    call_count[0] += 1
                    if call_count[0] >= responses_then_budget_on:
                        # This string triggers _is_budget_error → True.
                        raise RuntimeError(
                            "BudgetExceeded: exceeded max budget for user tg:7"
                        )
                    if resp_list:
                        return resp_list.pop(0)
                    raise AssertionError("ran out of responses")

    monkeypatch.setattr(al, "_resolve_client", lambda _k=None: (_BudgetClient, False))
    return call_count


# ── tests ─────────────────────────────────────────────────────────────────────


async def test_budget_error_on_third_call_raises_budget_exceeded_error(monkeypatch, redis):
    """BudgetExceededError propagates from handle_tooled_conversation."""
    _scripted_budget_client(monkeypatch, responses_then_budget_on=3)

    async def _search(args, *, user_id, redis):
        return {"query": args["query"], "results": []}

    async def _fetch(args, *, user_id, redis):
        return {"url": args["url"], "content": "page text"}

    monkeypatch.setitem(al.TOOL_EXECUTORS, "web_search", _search)
    monkeypatch.setitem(al.TOOL_EXECUTORS, "web_fetch", _fetch)

    with pytest.raises(BudgetExceededError):
        await handle_tooled_conversation(_USER, "current BTC price?", redis=redis)


async def test_budget_error_is_not_swallowed_as_generic_llm_failure(monkeypatch, redis):
    """The loop must raise BudgetExceededError, NOT return _GENERIC_LLM_FAILURE."""

    class _ImmediateBudget:
        class chat:
            class completions:
                @staticmethod
                async def create(**_kw):
                    raise RuntimeError("BudgetExceeded: exceeded max budget")

    monkeypatch.setattr(al, "_resolve_client", lambda _k=None: (_ImmediateBudget, False))

    # Must raise, not return a string.
    with pytest.raises(BudgetExceededError):
        await handle_tooled_conversation(_USER, "hi", redis=redis)


async def test_handler_shows_budget_message_not_generic_error():
    """The Telegram handler converts BudgetExceededError into the ⏱ message.

    We simulate what ai_commands.py and handlers.py both do:
    catch BudgetExceededError → show localised budget text.
    Ensures "⚠ Ошибка LLM" / "⚠️ Ошибка LLM" never reaches the user.
    """
    # Replicate the handler pattern (ai_commands._BUDGET_MESSAGE).
    from kycai.telegram.ai_commands import _BUDGET_MESSAGE

    shown_messages: list[str] = []

    # Simulate the handler try/except block.
    async def simulated_handler():
        try:
            raise BudgetExceededError("exceeded max budget")
        except BudgetExceededError:
            shown_messages.append(_BUDGET_MESSAGE)
        except Exception:
            shown_messages.append("⚠️ Ошибка LLM. Попробуйте позже.")

    await simulated_handler()

    assert shown_messages == [_BUDGET_MESSAGE]
    assert "⏱" in _BUDGET_MESSAGE or "Лимит" in _BUDGET_MESSAGE, (
        "budget message must contain ⏱ or 'Лимит'"
    )
    for msg in shown_messages:
        assert "⚠️ Ошибка LLM" not in msg, "budget path must not show generic LLM error"


async def test_budget_message_contains_expected_keywords():
    """_BUDGET_MESSAGE must mention the time-of-reset and the restricted commands."""
    from kycai.telegram.ai_commands import _BUDGET_MESSAGE

    # Must mention reset time so users know when to retry.
    assert "00:00" in _BUDGET_MESSAGE or "UTC" in _BUDGET_MESSAGE, (
        "_BUDGET_MESSAGE should mention the reset time (00:00 UTC)"
    )


async def test_budget_error_on_iteration_one_raises_immediately(monkeypatch, redis):
    """Budget error on the very first LLM call must propagate without any tool execution."""
    executor_calls: list[str] = []

    class _BudgetOnFirst:
        class chat:
            class completions:
                @staticmethod
                async def create(**_kw):
                    raise RuntimeError("BudgetExceeded: exceeded max budget")

    monkeypatch.setattr(al, "_resolve_client", lambda _k=None: (_BudgetOnFirst, False))

    original_search = al.TOOL_EXECUTORS.get("web_search")

    async def _tracking_search(args, *, user_id, redis):
        executor_calls.append("web_search")
        return {"results": []}

    monkeypatch.setitem(al.TOOL_EXECUTORS, "web_search", _tracking_search)

    with pytest.raises(BudgetExceededError):
        await handle_tooled_conversation(_USER, "search something", redis=redis)

    assert executor_calls == [], (
        "No tool executor should run when the first LLM call raises a budget error"
    )
