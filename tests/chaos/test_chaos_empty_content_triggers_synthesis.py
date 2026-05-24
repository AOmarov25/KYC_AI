"""Chaos scenario 5 — empty final content triggers synthesis retry.

Verifies Phase 5.4 behaviour in agent_loop:
- When tools ran but the LLM returns empty content, the loop attempts a
  synthesis retry via an extra completions.create(tool_choice="none") call.
- When the retry also returns empty, the loop emits an
  agent_loop.empty_content_with_tools warning and returns the user-visible
  fallback text (which must contain "⚠" and mention "инструменты" or "tools").
- The synthesis retry call is confirmed by asserting tool_choice="none" in
  the kwargs recorded by our scripted client.
"""

from __future__ import annotations

from typing import Any

import pytest

from kycai.agents import agent_loop as al
from kycai.agents.agent_loop import handle_tooled_conversation
from tests.fake_redis import FakeRedis

_USER = "tg:33"


@pytest.fixture
def redis() -> FakeRedis:
    return FakeRedis()


# ── scripted client ───────────────────────────────────────────────────────────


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


class _RecordingClient:
    """Client that replays a sequence of responses and records all kwargs."""

    def __init__(self, responses: list[_FakeResp]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

        class _Completions:
            _outer = self

            async def create(self_inner, **kwargs):
                self.calls.append(kwargs)
                if not self._responses:
                    raise AssertionError("_RecordingClient: no more responses")
                return self._responses.pop(0)

        class _Chat:
            completions = _Completions()

        self.chat = _Chat()


def _patch_recording(monkeypatch, responses: list[_FakeResp]) -> _RecordingClient:
    client = _RecordingClient(responses)
    monkeypatch.setattr(al, "_resolve_client", lambda _k=None: (client, False))
    return client


# ── tests ─────────────────────────────────────────────────────────────────────


async def test_synthesis_retry_fires_with_tool_choice_none(monkeypatch, redis):
    """Synthesis retry call must use tool_choice="none".

    Sequence:
      Call 1 → tool_call web_search
      Call 2 → empty content (tools ran, model yielded nothing)
      Call 3 → synthesis retry (tool_choice="none") → returns real answer
    """
    client = _patch_recording(monkeypatch, [
        # Iter 1: LLM requests a web_search.
        _FakeResp(_FakeMsg(
            content=None,
            tool_calls=[_FakeTool("t1", "web_search", '{"query": "topic"}')],
        )),
        # Iter 2: LLM returns empty content (simulates exhausted max_tokens).
        _FakeResp(_FakeMsg(content="")),
        # Synthesis retry: returns actual answer.
        _FakeResp(_FakeMsg(content="Here is the synthesized answer.")),
    ])

    async def _search(args, *, user_id, redis):
        return {
            "query": args["query"],
            "results": [
                {"title": "Result", "url": "https://x.com/r", "snippet": "data", "engine": "ddg"}
            ],
        }

    monkeypatch.setitem(al.TOOL_EXECUTORS, "web_search", _search)

    result = await handle_tooled_conversation(_USER, "question", redis=redis)

    # Final answer must be from the synthesis retry.
    assert "Here is the synthesized answer." in result

    # Find the synthesis retry call: it must have tool_choice="none".
    tool_choice_none_calls = [c for c in client.calls if c.get("tool_choice") == "none"]
    assert len(tool_choice_none_calls) >= 1, (
        f"Expected at least one call with tool_choice='none' (synthesis retry). "
        f"All tool_choice values: {[c.get('tool_choice') for c in client.calls]}"
    )


async def test_synthesis_retry_fires_extra_call_beyond_main_loop(monkeypatch, redis):
    """After empty content the client must see MORE calls than the main loop iterations."""
    client = _patch_recording(monkeypatch, [
        _FakeResp(_FakeMsg(
            content=None,
            tool_calls=[_FakeTool("t1", "web_search", '{"query": "x"}')],
        )),
        _FakeResp(_FakeMsg(content="")),  # empty → triggers retry
        _FakeResp(_FakeMsg(content="retry answer")),
    ])

    async def _search(args, *, user_id, redis):
        return {"query": args["query"], "results": []}

    monkeypatch.setitem(al.TOOL_EXECUTORS, "web_search", _search)

    await handle_tooled_conversation(_USER, "q", redis=redis)

    # 3 calls: iter1 (tool_call), iter2 (empty), iter3 (synthesis retry).
    assert len(client.calls) == 3, (
        f"Expected 3 LLM calls (2 loop + 1 retry), got {len(client.calls)}"
    )


async def test_when_synthesis_retry_also_empty_returns_fallback_text(monkeypatch, redis):
    """If both the main loop and the retry return empty, the user sees the fallback warning."""
    # Iter 1: tool call
    # Iter 2: empty
    # Synthesis retry: also empty
    _patch_recording(monkeypatch, [
        _FakeResp(_FakeMsg(
            content=None,
            tool_calls=[_FakeTool("t1", "web_search", '{"query": "q"}')],
        )),
        _FakeResp(_FakeMsg(content="")),  # main loop result: empty
        _FakeResp(_FakeMsg(content="")),  # synthesis retry result: also empty
    ])

    async def _search(args, *, user_id, redis):
        return {"query": args["query"], "results": []}

    monkeypatch.setitem(al.TOOL_EXECUTORS, "web_search", _search)

    result = await handle_tooled_conversation(_USER, "q", redis=redis)

    # User should see a meaningful fallback, never an empty string.
    assert result.strip(), "fallback result must not be empty"
    assert "⚠" in result, "fallback must contain ⚠ warning indicator"


async def test_when_synthesis_retry_also_empty_fallback_mentions_tools(monkeypatch, redis):
    """Fallback text must acknowledge that tools ran (helps user understand what happened)."""
    _patch_recording(monkeypatch, [
        _FakeResp(_FakeMsg(
            content=None,
            tool_calls=[_FakeTool("t1", "web_search", '{"query": "q"}')],
        )),
        _FakeResp(_FakeMsg(content="")),
        _FakeResp(_FakeMsg(content="")),
    ])

    async def _search(args, *, user_id, redis):
        return {"query": args["query"], "results": []}

    monkeypatch.setitem(al.TOOL_EXECUTORS, "web_search", _search)

    result = await handle_tooled_conversation(_USER, "q", redis=redis)

    # The production string at line ~720 says "инструменты сработали" /
    # "tools ran" — check that tone is preserved.
    lower = result.lower()
    assert "инструмент" in lower or "tool" in lower or "переформулируй" in lower, (
        f"Fallback text should mention tools or rephrasing, got: {result!r}"
    )


async def test_no_synthesis_retry_when_tools_never_ran(monkeypatch, redis):
    """synthesis_retry block must NOT fire when no tools were executed."""
    client = _patch_recording(monkeypatch, [
        # Single iteration, no tool calls, empty content.
        _FakeResp(_FakeMsg(content="")),
    ])

    result = await handle_tooled_conversation(_USER, "hi", redis=redis)

    # Only one LLM call should have been made (no retry for non-tool turns).
    assert len(client.calls) == 1, (
        "synthesis retry must not fire when tools were not used"
    )
    # An empty non-tool response is currently returned as-is (no fallback guard).
    # This test documents that behaviour rather than asserting specific text.
    assert isinstance(result, str)
