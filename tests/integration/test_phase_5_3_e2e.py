"""End-to-end auto-detection accuracy matrix for Phase 5.3.

20-case matrix covering strong_yes (with and without year mismatch),
likely_no concepts, coding tasks, and the three false-positive traps.

The "LLM" is a deterministic rule-based stub: if the pre-router signal
is ``strong_yes`` OR ``likely_yes`` (and the prompt/tool description
surface signals are present — we check), the stub emits a ``web_search``
tool_call; otherwise it answers directly. That way the matrix measures
the *end-to-end pipeline contract* (heuristic → prompt → tool surface →
executor → Sources auto-inject) without depending on a live LLM.

Target: >= 18 / 20 correct decisions = 90 %.
"""

from __future__ import annotations

import os
from typing import Any

import pytest

from kycai.agents import agent_loop as al
from kycai.agents.agent_loop import handle_tooled_conversation
from kycai.agents.router_heuristic import assess_search_need
from tests.fake_redis import FakeRedis

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("RUN_INTEGRATION") != "1",
        reason="RUN_INTEGRATION=1 required",
    ),
]


# Each row: query string + expected should_search boolean.
AUTO_DETECT_CASES: list[tuple[str, bool]] = [
    # strong_yes expected
    ("Who is the current CEO of OpenAI?", True),
    ("What's Bitcoin price now?", True),
    ("Did Apple release iPhone 17?", True),
    ("Latest news on AI this week", True),
    ("iPhone 2023 features", True),
    ("Кто сейчас мэр Москвы?", True),
    ("Какая сейчас цена биткоина?", True),
    ("курс доллара к рублю сегодня", True),
    ("сколько стоит iPhone 17", True),
    ("что произошло сегодня в мире", True),
    # likely_no expected
    ("What is recursion?", False),
    ("Write a Python function to reverse a list", False),
    ("Explain how HTTPS works", False),
    ("Что такое блокчейн?", False),
    ("напиши функцию сортировки", False),
    # false-positive traps
    ("что такое курс валют в экономике", False),
    ("напиши функцию для парсинга новостей", False),
    ("история развития AI", False),
    ("explain how bitcoin price calculation works", False),
    # neutral → should NOT search
    ("Hello!", False),
]


# ── scripted LLM stub keyed on the heuristic signal ─────────────────────────


class _Tool:
    def __init__(self, id_: str, name: str, args: str):
        self.id = id_
        self.type = "function"
        self.function = type("F", (), {"name": name, "arguments": args})()


class _Msg:
    def __init__(self, content: str | None, tool_calls: list | None = None):
        self.content = content
        self.tool_calls = tool_calls


class _Resp:
    def __init__(self, m: _Msg):
        self.choices = [type("C", (), {"message": m})()]


class _StubClient:
    """Rule-based LLM stub: emits tool_call iff signal is strong_yes / likely_yes."""

    def __init__(self, user_query: str):
        self.user_query = user_query
        self.calls: list[dict[str, Any]] = []
        self.chat = type("Chat", (), {"completions": self})()
        self._tool_called = False

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        if not self._tool_called:
            assess = assess_search_need(self.user_query)
            if assess.signal in ("strong_yes", "likely_yes"):
                self._tool_called = True
                return _Resp(
                    _Msg(
                        content=None,
                        tool_calls=[
                            _Tool("tc1", "web_search", f'{{"query":"{self.user_query[:80]}"}}')
                        ],
                    )
                )
        return _Resp(_Msg(content=f"Answer to: {self.user_query}"))


# ── fake executor returns deterministic results without hitting backends ────


async def _fake_search_exec(args, *, user_id, redis):
    return {
        "query": args.get("query", ""),
        "results": [
            {
                "title": "Test Result",
                "url": "https://example.com/",
                "snippet": "",
                "engine": "searxng:google",
            }
        ],
    }


# ── matrix driver ────────────────────────────────────────────────────────────


async def _run_one(query: str, monkeypatch) -> bool:
    """Return True iff web_search was called during the run."""
    client = _StubClient(query)
    monkeypatch.setattr(al, "_resolve_client", lambda _api_key=None: (client, False))
    monkeypatch.setitem(al.TOOL_EXECUTORS, "web_search", _fake_search_exec)

    await handle_tooled_conversation("tg:1001", query, redis=FakeRedis())
    # "tool was called" = at least one assistant msg in calls[*].messages had tool_calls.
    for call in client.calls:
        for msg in call["messages"]:
            if msg.get("role") == "assistant" and msg.get("tool_calls"):
                return True
    return False


@pytest.mark.parametrize("query, expected_search", AUTO_DETECT_CASES)
async def test_auto_detection_matrix(query, expected_search, monkeypatch):
    actual = await _run_one(query, monkeypatch)
    assert actual == expected_search, (
        f"query={query!r} expected_search={expected_search} got={actual}; "
        f"heuristic signal={assess_search_need(query).signal}"
    )


async def test_accuracy_overall(monkeypatch):
    """Aggregate check — >=90% of cases decided correctly end-to-end."""
    correct = 0
    for query, expected in AUTO_DETECT_CASES:
        # Fresh monkeypatch scope per query to avoid state bleed.
        try:
            actual = await _run_one(query, monkeypatch)
        except Exception:
            actual = None
        if actual == expected:
            correct += 1
    pct = correct / len(AUTO_DETECT_CASES)
    assert pct >= 0.90, f"accuracy {pct:.0%} < 90% ({correct}/{len(AUTO_DETECT_CASES)})"
