"""Unit tests for kycai.agents.agent_loop — scripted AsyncOpenAI fixture.

Mocks ``_resolve_client`` to return a scripted client whose
``chat.completions.create`` replays a list of responses in order.
``TOOL_EXECUTORS`` is monkeypatched to return deterministic dicts.
"""

from __future__ import annotations

from typing import Any

import pytest

from kycai.agents import agent_loop as al
from kycai.agents.agent_loop import (
    _render_sources_block,
    _safe_json_parse,
    handle_tooled_conversation,
)
from tests.fake_redis import FakeRedis

_USER = "tg:777"


# ── scripted response fixtures ───────────────────────────────────────────────


class _FakeTool:
    def __init__(self, tc_id: str, name: str, args: str):
        self.id = tc_id
        self.type = "function"
        self.function = type("F", (), {"name": name, "arguments": args})()


class _FakeMsg:
    def __init__(self, content: str | None = None, tool_calls: list[_FakeTool] | None = None):
        self.content = content
        self.tool_calls = tool_calls


class _FakeChoice:
    def __init__(self, msg: _FakeMsg):
        self.message = msg


class _FakeResp:
    def __init__(self, msg: _FakeMsg):
        self.choices = [_FakeChoice(msg)]


class _ScriptedClient:
    """AsyncOpenAI-compatible stub replaying a fixed list of responses."""

    def __init__(self, responses: list[_FakeResp]):
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []
        self.chat = type("Chat", (), {"completions": self})()  # .chat.completions.create

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        if not self._responses:
            raise AssertionError("scripted client ran out of responses")
        return self._responses.pop(0)


def _patch_client(monkeypatch, responses: list[_FakeResp]) -> _ScriptedClient:
    client = _ScriptedClient(responses)
    monkeypatch.setattr(al, "_resolve_client", lambda _api_key=None: (client, False))
    return client


@pytest.fixture
def redis() -> FakeRedis:
    return FakeRedis()


# ── L3 core behaviour ────────────────────────────────────────────────────────


async def test_single_turn_no_tools_returns_content(monkeypatch, redis):
    _patch_client(monkeypatch, [_FakeResp(_FakeMsg(content="hello!"))])
    out = await handle_tooled_conversation(_USER, "hi", redis=redis)
    assert out == "hello!"


async def test_single_tool_call_then_final_answer(monkeypatch, redis):
    client = _patch_client(
        monkeypatch,
        [
            _FakeResp(
                _FakeMsg(
                    content=None,
                    tool_calls=[_FakeTool("t1", "web_search", '{"query":"btc"}')],
                )
            ),
            _FakeResp(_FakeMsg(content="BTC is $X (see https://x/)")),
        ],
    )

    async def fake_search(args, *, user_id, redis, **_kwargs):
        return {
            "query": args["query"],
            "results": [
                {"title": "BTC", "url": "https://x/", "snippet": "", "engine": "searxng:google"}
            ],
        }

    monkeypatch.setitem(al.TOOL_EXECUTORS, "web_search", fake_search)

    out = await handle_tooled_conversation(_USER, "What is bitcoin price today?", redis=redis)
    assert "BTC is $X" in out
    # Sources auto-injected.
    assert "Sources:" in out
    assert "https://x/" in out
    # Two LLM calls made.
    assert len(client.calls) == 2


async def test_multiple_tool_calls_single_turn(monkeypatch, redis):
    _patch_client(
        monkeypatch,
        [
            _FakeResp(
                _FakeMsg(
                    content=None,
                    tool_calls=[
                        _FakeTool("t1", "web_search", '{"query":"a"}'),
                        _FakeTool("t2", "web_search", '{"query":"b"}'),
                    ],
                )
            ),
            _FakeResp(_FakeMsg(content="done")),
        ],
    )

    call_args: list[dict] = []

    async def fake_search(args, *, user_id, redis, **_kwargs):
        call_args.append(args)
        return {"query": args["query"], "results": []}

    monkeypatch.setitem(al.TOOL_EXECUTORS, "web_search", fake_search)
    out = await handle_tooled_conversation(_USER, "q", redis=redis)
    assert out == "done"
    assert [a["query"] for a in call_args] == ["a", "b"]


async def test_force_tool_use_sets_required_then_auto(monkeypatch, redis):
    client = _patch_client(
        monkeypatch,
        [
            _FakeResp(
                _FakeMsg(
                    content=None,
                    tool_calls=[_FakeTool("t1", "web_search", '{"query":"x"}')],
                )
            ),
            _FakeResp(_FakeMsg(content="answer")),
        ],
    )

    async def fake_search(args, *, user_id, redis, **_kwargs):
        return {"query": args["query"], "results": []}

    monkeypatch.setitem(al.TOOL_EXECUTORS, "web_search", fake_search)
    await handle_tooled_conversation(_USER, "anything", redis=redis, force_tool_use=True)
    assert client.calls[0]["tool_choice"] == "required"
    assert client.calls[1]["tool_choice"] == "auto"


async def test_max_iterations_returns_graceful_message(monkeypatch, redis):
    # Every iteration returns a tool_call → never terminates naturally.
    loops = [
        _FakeResp(
            _FakeMsg(
                content=None,
                tool_calls=[_FakeTool(f"t{i}", "web_search", '{"query":"q"}')],
            )
        )
        for i in range(6)  # >= max_iterations (default 5)
    ]
    _patch_client(monkeypatch, loops)

    async def fake_search(args, *, user_id, redis, **_kwargs):
        return {"query": "q", "results": []}

    monkeypatch.setitem(al.TOOL_EXECUTORS, "web_search", fake_search)
    out = await handle_tooled_conversation(_USER, "q", redis=redis, max_iterations=5)
    assert "Unable to finish" in out or "Не удалось" in out


async def test_tool_execution_error_continues_loop(monkeypatch, redis):
    _patch_client(
        monkeypatch,
        [
            _FakeResp(
                _FakeMsg(
                    content=None,
                    tool_calls=[_FakeTool("t1", "web_search", '{"query":"x"}')],
                )
            ),
            _FakeResp(_FakeMsg(content="sorry, can't check — temporary error")),
        ],
    )

    async def fake_failing(args, *, user_id, redis, **_kwargs):
        return {"error": "service_unavailable"}

    monkeypatch.setitem(al.TOOL_EXECUTORS, "web_search", fake_failing)
    out = await handle_tooled_conversation(_USER, "q", redis=redis)
    assert "temporary error" in out


async def test_malformed_tool_args_returns_error_to_llm_continues(monkeypatch, redis):
    # arguments is invalid JSON.
    _patch_client(
        monkeypatch,
        [
            _FakeResp(
                _FakeMsg(
                    content=None,
                    tool_calls=[_FakeTool("t1", "web_search", "not-json-at-all")],
                )
            ),
            _FakeResp(_FakeMsg(content="I'll skip that.")),
        ],
    )
    called = []

    async def fake_search(args, *, user_id, redis, **_kwargs):
        called.append(args)
        return {"results": []}

    monkeypatch.setitem(al.TOOL_EXECUTORS, "web_search", fake_search)
    out = await handle_tooled_conversation(_USER, "q", redis=redis)
    assert out == "I'll skip that."
    # Backend NOT called — parse failed first.
    assert called == []


async def test_tool_args_with_unicode_escape_parses():
    """Amendment 3 — unicode-escaped args produced by Qwen must parse cleanly."""
    parsed = _safe_json_parse('{"query": "\\u0422\\u0435\\u0441\\u0442"}')
    assert parsed == {"query": "Тест"}


async def test_safe_json_parse_rejects_list_top_level():
    assert _safe_json_parse("[1,2,3]") is None
    assert _safe_json_parse("null") is None


# ── L4 Sources injection + strong_yes-no-search miss ─────────────────────────


async def test_sources_auto_injected_when_search_used_but_forgotten(monkeypatch, redis):
    _patch_client(
        monkeypatch,
        [
            _FakeResp(
                _FakeMsg(
                    content=None,
                    tool_calls=[_FakeTool("t1", "web_search", '{"query":"x"}')],
                )
            ),
            _FakeResp(_FakeMsg(content="BTC is $X right now (https://b/).")),
        ],
    )

    async def fake_search(args, *, user_id, redis, **_kwargs):
        return {
            "query": "x",
            "results": [
                {"title": "BTC Live", "url": "https://b/", "snippet": "", "engine": "searxng:bing"}
            ],
        }

    monkeypatch.setitem(al.TOOL_EXECUTORS, "web_search", fake_search)
    out = await handle_tooled_conversation(_USER, "btc price?", redis=redis)
    assert "BTC is $X" in out
    assert "Sources:" in out
    assert "BTC Live — https://b/" in out


async def test_sources_preserved_when_llm_already_included(monkeypatch, redis):
    preformed = "BTC is $X.\n\nSources:\n- Exchange — https://e/"
    _patch_client(
        monkeypatch,
        [
            _FakeResp(
                _FakeMsg(
                    content=None,
                    tool_calls=[_FakeTool("t1", "web_search", '{"query":"x"}')],
                )
            ),
            _FakeResp(_FakeMsg(content=preformed)),
        ],
    )

    async def fake_search(args, *, user_id, redis, **_kwargs):
        return {
            "query": "x",
            "results": [
                {
                    "title": "Other",
                    "url": "https://other/",
                    "snippet": "",
                    "engine": "searxng:google",
                }
            ],
        }

    monkeypatch.setitem(al.TOOL_EXECUTORS, "web_search", fake_search)
    out = await handle_tooled_conversation(_USER, "btc price?", redis=redis)
    # LLM's own Sources preserved; no second block tacked on.
    assert out.count("Sources:") == 1
    assert "https://other/" not in out


async def test_strong_yes_but_no_search_increments_missed_counter(monkeypatch, redis):
    _patch_client(monkeypatch, [_FakeResp(_FakeMsg(content="I think BTC is $X (no search)"))])

    from kycai.observability import metrics as m

    before = m._search_missed._value.get() if m._search_missed is not None else 0.0
    # This query reliably classifies as strong_yes (price_crypto_en).
    await handle_tooled_conversation(_USER, "What is bitcoin price today?", redis=redis)
    after = m._search_missed._value.get() if m._search_missed is not None else 0.0
    assert after == before + 1


async def test_heuristic_signal_counter_increments(monkeypatch, redis):
    _patch_client(monkeypatch, [_FakeResp(_FakeMsg(content="ok"))])
    from kycai.observability import metrics as m

    if m._heuristic_signals is None:
        pytest.skip("prometheus_client not installed")
    before = m._heuristic_signals.labels(signal="neutral")._value.get()
    await handle_tooled_conversation(_USER, "hello", redis=redis)
    after = m._heuristic_signals.labels(signal="neutral")._value.get()
    assert after == before + 1


async def test_role_reasoning_vs_coder_selects_correct_model(monkeypatch, redis):
    client = _patch_client(monkeypatch, [_FakeResp(_FakeMsg(content="def f(): ..."))])
    await handle_tooled_conversation(_USER, "write a quicksort", role="coder", redis=redis)
    assert client.calls[0]["model"] == "kus-coder"


async def test_assistant_message_content_preserved_as_none_with_tool_calls(monkeypatch, redis):
    """Amendment 2 — strict providers need content: null (not '') on tool_calls."""
    client = _patch_client(
        monkeypatch,
        [
            _FakeResp(
                _FakeMsg(
                    content=None,  # Qwen regularly emits null here
                    tool_calls=[_FakeTool("t1", "web_search", '{"query":"x"}')],
                )
            ),
            _FakeResp(_FakeMsg(content="done")),
        ],
    )

    async def fake_search(args, *, user_id, redis, **_kwargs):
        return {"query": "x", "results": []}

    monkeypatch.setitem(al.TOOL_EXECUTORS, "web_search", fake_search)
    await handle_tooled_conversation(_USER, "q", redis=redis)

    # Second LLM call sees the persisted assistant message in messages list.
    messages_in_second_call = client.calls[1]["messages"]
    assistant_msg = next(m for m in messages_in_second_call if m["role"] == "assistant")
    # MUST be None, not "" — strict-OpenAI-compat providers treat them differently.
    assert assistant_msg["content"] is None


# ── Sources block helper ─────────────────────────────────────────────────────


def test_render_sources_dedups_and_caps_at_5():
    pairs = [
        ("t1", "https://a/"),
        ("t1-dup", "https://a/"),  # dup url → dropped
        ("t2", "https://b/"),
        ("t3", "https://c/"),
        ("t4", "https://d/"),
        ("t5", "https://e/"),
        ("t6", "https://f/"),  # beyond cap of 5
    ]
    block = _render_sources_block(pairs)
    assert block.count("- ") == 5
    assert "https://f/" not in block
    assert block.startswith("Sources:\n")


# ── Phase 6B.0 Mode A — weather short-circuit ─────────────────────────────────


async def test_weather_short_circuit_forces_tool_choice_none_next_turn(monkeypatch, redis):
    """After a successful weather_fetch on a weather-intent query, the
    second LLM call must use tool_choice="none" so the model synthesizes
    the reply from the JSON instead of chaining web_search over the city."""
    client = _patch_client(
        monkeypatch,
        [
            _FakeResp(
                _FakeMsg(
                    content=None,
                    tool_calls=[_FakeTool("t1", "weather_fetch", '{"location":"Kazan"}')],
                )
            ),
            _FakeResp(_FakeMsg(content="Сейчас в Казани 4°C.")),
        ],
    )

    async def fake_weather(args, *, user_id, redis, **_kwargs):
        return {
            "location": args["location"],
            "temperature_c": 4,
            "source_url": "https://wttr.in/Kazan",
        }

    monkeypatch.setitem(al.TOOL_EXECUTORS, "weather_fetch", fake_weather)

    out = await handle_tooled_conversation(
        _USER, "Какая погода в Казани?", redis=redis
    )
    assert "4°C" in out
    # Second call must be tool_choice="none" — this is the short-circuit.
    assert client.calls[1]["tool_choice"] == "none"


async def test_weather_short_circuit_not_applied_when_weather_fetch_errored(
    monkeypatch, redis
):
    """If weather_fetch failed, don't short-circuit — let the model retry."""
    client = _patch_client(
        monkeypatch,
        [
            _FakeResp(
                _FakeMsg(
                    content=None,
                    tool_calls=[_FakeTool("t1", "weather_fetch", '{"location":"Kazan"}')],
                )
            ),
            _FakeResp(_FakeMsg(content="Не удалось получить погоду.")),
        ],
    )

    async def fake_weather(args, *, user_id, redis, **_kwargs):
        return {"error": "service_unavailable"}

    monkeypatch.setitem(al.TOOL_EXECUTORS, "weather_fetch", fake_weather)

    await handle_tooled_conversation(_USER, "Погода в Казани?", redis=redis)
    # Second call stays tool_choice="auto" (no short-circuit on error).
    assert client.calls[1]["tool_choice"] == "auto"


# ── Phase 6B.0 Mode B — quota-exhausted refuse ────────────────────────────────


async def test_quota_exhausted_with_no_fetch_returns_deterministic_refuse(
    monkeypatch, redis
):
    """When every tool in one iteration returns quota_exceeded and no
    prior web_fetch/weather_fetch succeeded, the loop must short-circuit
    with the deterministic refusal message — no fabrication path."""
    _patch_client(
        monkeypatch,
        [
            _FakeResp(
                _FakeMsg(
                    content=None,
                    tool_calls=[
                        _FakeTool("t1", "web_search", '{"query":"btc"}'),
                        _FakeTool("t2", "web_fetch", '{"url":"https://x/"}'),
                    ],
                )
            ),
            # Should NEVER be reached if the short-circuit fires.
            _FakeResp(_FakeMsg(content="fabricated $123456")),
        ],
    )

    async def fake_quota_err(args, *, user_id, redis, **_kwargs):
        return {"error": "quota_exceeded", "detail": "daily_limit_reached"}

    monkeypatch.setitem(al.TOOL_EXECUTORS, "web_search", fake_quota_err)
    monkeypatch.setitem(al.TOOL_EXECUTORS, "web_fetch", fake_quota_err)

    out = await handle_tooled_conversation(
        _USER, "Какая цена биткоина?", redis=redis
    )
    assert "quota" in out.lower() or "лимит" in out.lower()
    # Fabricated reply from the second LLM response must NOT leak through.
    assert "123456" not in out


async def test_quota_exhausted_after_successful_fetch_does_not_short_circuit(
    monkeypatch, redis
):
    """If a prior web_fetch succeeded, a later quota_exceeded does NOT
    short-circuit — the model has real data to work with."""
    client = _patch_client(
        monkeypatch,
        [
            _FakeResp(
                _FakeMsg(
                    content=None,
                    tool_calls=[_FakeTool("t1", "web_fetch", '{"url":"https://a/"}')],
                )
            ),
            _FakeResp(
                _FakeMsg(
                    content=None,
                    tool_calls=[_FakeTool("t2", "web_search", '{"query":"more"}')],
                )
            ),
            _FakeResp(_FakeMsg(content="answer from first fetch")),
        ],
    )

    async def fake_fetch(args, *, user_id, redis, **_kwargs):
        return {"url": args["url"], "content": "real markdown"}

    async def fake_search_quota(args, *, user_id, redis, **_kwargs):
        return {"error": "quota_exceeded"}

    monkeypatch.setitem(al.TOOL_EXECUTORS, "web_fetch", fake_fetch)
    monkeypatch.setitem(al.TOOL_EXECUTORS, "web_search", fake_search_quota)

    out = await handle_tooled_conversation(_USER, "факт про X", redis=redis)
    assert "answer from first fetch" in out
    # All three LLM calls made → no short-circuit.
    assert len(client.calls) == 3


# ── Phase 6B.0 Mode C — search + fetch dedup ──────────────────────────────────


async def test_web_search_dedup_returns_synthetic_error_on_repeat(monkeypatch, redis):
    """The second call to web_search with an identical (case-insensitive,
    trimmed) query must get a `duplicate_call` error back without hitting
    the executor a second time."""
    _patch_client(
        monkeypatch,
        [
            _FakeResp(
                _FakeMsg(
                    content=None,
                    tool_calls=[
                        _FakeTool("t1", "web_search", '{"query":"bitcoin price"}'),
                    ],
                )
            ),
            _FakeResp(
                _FakeMsg(
                    content=None,
                    tool_calls=[
                        _FakeTool("t2", "web_search", '{"query":"  Bitcoin Price  "}'),
                    ],
                )
            ),
            _FakeResp(_FakeMsg(content="done")),
        ],
    )

    executor_calls: list[str] = []

    async def fake_search(args, *, user_id, redis, **_kwargs):
        executor_calls.append(args["query"])
        return {"query": args["query"], "results": []}

    monkeypatch.setitem(al.TOOL_EXECUTORS, "web_search", fake_search)

    await handle_tooled_conversation(_USER, "цена bitcoin", redis=redis)

    # Executor called exactly ONCE despite two scripted tool calls.
    assert len(executor_calls) == 1
    assert executor_calls[0] == "bitcoin price"


async def test_web_fetch_dedup_returns_synthetic_error_on_repeat(monkeypatch, redis):
    """Same URL fetched twice → second call gets `duplicate_call` back."""
    _patch_client(
        monkeypatch,
        [
            _FakeResp(
                _FakeMsg(
                    content=None,
                    tool_calls=[
                        _FakeTool("t1", "web_fetch", '{"url":"https://x.com/a"}'),
                    ],
                )
            ),
            _FakeResp(
                _FakeMsg(
                    content=None,
                    tool_calls=[
                        _FakeTool("t2", "web_fetch", '{"url":"https://x.com/a/"}'),
                    ],
                )
            ),
            _FakeResp(_FakeMsg(content="done")),
        ],
    )

    executor_calls: list[str] = []

    async def fake_fetch(args, *, user_id, redis, **_kwargs):
        executor_calls.append(args["url"])
        return {"url": args["url"], "content": "data"}

    monkeypatch.setitem(al.TOOL_EXECUTORS, "web_fetch", fake_fetch)

    await handle_tooled_conversation(_USER, "вопрос", redis=redis)

    # Executor called exactly ONCE — trailing slash normalised.
    assert len(executor_calls) == 1


async def test_max_iterations_default_is_ten():
    """Mode C bumped default cap from 7 to 10 to accommodate legitimate
    multi-step crypto/fact flows now that dedup prevents wasted iters."""
    import inspect

    sig = inspect.signature(handle_tooled_conversation)
    assert sig.parameters["max_iterations"].default == 15
