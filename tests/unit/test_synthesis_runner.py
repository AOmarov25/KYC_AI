"""Tests for the guided-synthesis runner.

Mock an OpenAI-compatible async client at the
``client.chat.completions.create`` boundary and verify the runner:

  * sends the right kwargs (response_format=json_schema with the
    dynamic enum, enable_thinking=False, tool_choice=none)
  * parses + validates valid JSON → renders to text
  * drops outcome lines whose cite_tool isn't in tools_succeeded
  * falls back to None on json/pydantic/transport errors
  * returns None when validation guts everything
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from kycai.agents.synthesis_runner import run_guided_synthesis


# ── shared fakes ────────────────────────────────────────────────────


def _fake_response(content: str) -> MagicMock:
    """Build a mock that quacks like an openai ChatCompletion response."""
    msg = MagicMock()
    msg.content = content
    choice = MagicMock()
    choice.message = msg
    resp = MagicMock()
    resp.choices = [choice]
    return resp


def _make_client(content: str | Exception):
    """Return a client whose chat.completions.create returns the
    given content (or raises if Exception)."""
    client = MagicMock()
    create = AsyncMock()
    if isinstance(content, Exception):
        create.side_effect = content
    else:
        create.return_value = _fake_response(content)
    client.chat.completions.create = create
    return client, create


_BASE_KWARGS = {
    "model": "kus-reasoning",
    "temperature": 1.0,
    "extra_body": {"chat_template_kwargs": {"enable_thinking": True}},
}

_BASE_MESSAGES: list[dict[str, Any]] = [
    {"role": "user", "content": "удали папку archive"},
    {
        "role": "assistant",
        "content": None,
        "tool_calls": [{"function": {"name": "cloud_delete"}}],
    },
    {"role": "tool", "name": "cloud_delete", "content": '{"ok": true}'},
]


# ── happy path ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_happy_path_renders_outcome_with_emoji():
    valid_json = json.dumps({
        "outcome_lines": [
            {
                "verb": "Удалил",
                "object": "папку archive",
                "cite_tool": "cloud_delete",
            }
        ],
        "context_lines": [],
    })
    client, create = _make_client(valid_json)

    res = await run_guided_synthesis(
        client=client,
        base_kwargs=_BASE_KWARGS,
        messages=_BASE_MESSAGES,
        succeeded_tools=["cloud_delete"],
        user_id="tg:1",
    )
    assert res is not None
    text, debug = res
    assert "🗑️" in text and "Удалил папку archive" in text
    assert debug["outcome_count"] == 1
    assert debug["refused"] is False


@pytest.mark.asyncio
async def test_happy_path_renders_outcome_plus_context():
    valid_json = json.dumps({
        "outcome_lines": [
            {"verb": "Удалил", "object": "archive", "cite_tool": "cloud_delete"},
        ],
        "context_lines": [{"text": "Сейчас в корне 2 файла."}],
    })
    client, _ = _make_client(valid_json)
    res = await run_guided_synthesis(
        client=client, base_kwargs=_BASE_KWARGS,
        messages=_BASE_MESSAGES, succeeded_tools=["cloud_delete"], user_id="tg:1",
    )
    assert res is not None
    text, _ = res
    assert "Удалил archive" in text
    assert "Сейчас в корне 2 файла." in text


@pytest.mark.asyncio
async def test_refusal_path():
    valid_json = json.dumps({
        "outcome_lines": [],
        "context_lines": [],
        "refusal": "Не нашёл папку archive.",
    })
    client, _ = _make_client(valid_json)
    res = await run_guided_synthesis(
        client=client, base_kwargs=_BASE_KWARGS,
        messages=_BASE_MESSAGES, succeeded_tools=[], user_id="tg:1",
    )
    assert res is not None
    text, debug = res
    assert text == "Не нашёл папку archive."
    assert debug["refused"] is True


# ── validation drops invalid lines ─────────────────────────────────


@pytest.mark.asyncio
async def test_drops_outcome_with_unauthorized_cite_tool():
    """If model somehow emits an outcome citing a tool NOT in
    succeeded_tools (xgrammar bypass / future regression), the
    runner must drop that line. Defence in depth."""
    valid_json = json.dumps({
        "outcome_lines": [
            {"verb": "Удалил", "object": "archive", "cite_tool": "cloud_delete"},
            # the lying line:
            {"verb": "Запустил", "object": "script.py", "cite_tool": "micro_run"},
        ],
        "context_lines": [],
    })
    client, _ = _make_client(valid_json)
    res = await run_guided_synthesis(
        client=client, base_kwargs=_BASE_KWARGS,
        messages=_BASE_MESSAGES,
        succeeded_tools=["cloud_delete"],   # micro_run NOT in this set
        user_id="tg:1",
    )
    assert res is not None
    text, debug = res
    assert "Удалил archive" in text
    assert "Запустил" not in text
    assert "script.py" not in text
    assert debug["outcome_count"] == 1


@pytest.mark.asyncio
async def test_all_lines_dropped_falls_back_to_none():
    """If every outcome line is dropped AND nothing else is in the
    output, runner returns None — caller must fall back to free-form."""
    valid_json = json.dumps({
        "outcome_lines": [
            {"verb": "x", "object": "y", "cite_tool": "ghost_tool"},
        ],
        "context_lines": [],
    })
    client, _ = _make_client(valid_json)
    res = await run_guided_synthesis(
        client=client, base_kwargs=_BASE_KWARGS,
        messages=_BASE_MESSAGES, succeeded_tools=["cloud_delete"], user_id="tg:1",
    )
    assert res is None


# ── transport / parse failures all return None ──────────────────────


@pytest.mark.asyncio
async def test_llm_call_raises_returns_none():
    client, _ = _make_client(RuntimeError("vllm timeout"))
    res = await run_guided_synthesis(
        client=client, base_kwargs=_BASE_KWARGS,
        messages=_BASE_MESSAGES, succeeded_tools=["cloud_delete"], user_id="tg:1",
    )
    assert res is None


@pytest.mark.asyncio
async def test_empty_content_returns_none():
    client, _ = _make_client("")
    res = await run_guided_synthesis(
        client=client, base_kwargs=_BASE_KWARGS,
        messages=_BASE_MESSAGES, succeeded_tools=["cloud_delete"], user_id="tg:1",
    )
    assert res is None


@pytest.mark.asyncio
async def test_malformed_json_returns_none():
    client, _ = _make_client("{ this is not json")
    res = await run_guided_synthesis(
        client=client, base_kwargs=_BASE_KWARGS,
        messages=_BASE_MESSAGES, succeeded_tools=["cloud_delete"], user_id="tg:1",
    )
    assert res is None


@pytest.mark.asyncio
async def test_valid_json_failing_pydantic_returns_none():
    """JSON that doesn't satisfy pydantic schema (e.g. wrong types)
    must be rejected, not silently rendered."""
    bad = json.dumps({
        "outcome_lines": [
            {"verb": 12345, "object": "x", "cite_tool": "cloud_delete"},
        ],
    })
    client, _ = _make_client(bad)
    res = await run_guided_synthesis(
        client=client, base_kwargs=_BASE_KWARGS,
        messages=_BASE_MESSAGES, succeeded_tools=["cloud_delete"], user_id="tg:1",
    )
    assert res is None


# ── kwargs structure pinned ─────────────────────────────────────────


@pytest.mark.asyncio
async def test_call_uses_response_format_with_dynamic_enum():
    valid_json = json.dumps({
        "outcome_lines": [
            {"verb": "x", "object": "y", "cite_tool": "cloud_delete"},
        ],
    })
    client, create = _make_client(valid_json)
    await run_guided_synthesis(
        client=client, base_kwargs=_BASE_KWARGS,
        messages=_BASE_MESSAGES,
        succeeded_tools=["cloud_delete", "cloud_list"], user_id="tg:1",
    )
    create.assert_called_once()
    call_kwargs = create.call_args.kwargs
    assert call_kwargs["tool_choice"] == "none"
    assert call_kwargs["tools"] is None

    rf = call_kwargs["response_format"]
    assert rf["type"] == "json_schema"
    js = rf["json_schema"]
    assert js["name"] == "kycai_synthesis_output"
    schema = js["schema"]
    # cite_tool enum dynamically shaped from succeeded_tools
    defs = schema.get("$defs") or schema.get("definitions") or {}
    cite = (
        defs.get("OutcomeLine", {}).get("properties", {}).get("cite_tool")
        or schema["properties"]["outcome_lines"]["items"]
                ["properties"]["cite_tool"]
    )
    assert cite["enum"] == ["cloud_delete", "cloud_list"]


@pytest.mark.asyncio
async def test_call_disables_thinking_in_extra_body():
    valid_json = json.dumps({"outcome_lines": [], "context_lines": [{"text": "ok"}]})
    client, create = _make_client(valid_json)
    await run_guided_synthesis(
        client=client, base_kwargs=_BASE_KWARGS,
        messages=_BASE_MESSAGES,
        succeeded_tools=[], user_id="tg:1",
    )
    create.assert_called_once()
    call_kwargs = create.call_args.kwargs
    extra = call_kwargs["extra_body"]
    assert extra["chat_template_kwargs"]["enable_thinking"] is False
    # original base_kwargs was True — verify deep copy
    assert _BASE_KWARGS["extra_body"]["chat_template_kwargs"]["enable_thinking"] is True


@pytest.mark.asyncio
async def test_call_overrides_temperature_to_zero():
    """Synthesis must be deterministic — override base sampling."""
    valid_json = json.dumps({"outcome_lines": [], "context_lines": [{"text": "ok"}]})
    client, create = _make_client(valid_json)
    base = dict(_BASE_KWARGS)
    base["temperature"] = 1.0
    await run_guided_synthesis(
        client=client, base_kwargs=base, messages=_BASE_MESSAGES,
        succeeded_tools=[], user_id="tg:1",
    )
    assert create.call_args.kwargs["temperature"] == 0.0


@pytest.mark.asyncio
async def test_call_uses_tight_max_tokens_default():
    """Default max_tokens should be 768 (was 2048) — synthesis output
    is short, no need to reserve a long budget."""
    valid_json = json.dumps({"outcome_lines": [], "context_lines": [{"text": "ok"}]})
    client, create = _make_client(valid_json)
    await run_guided_synthesis(
        client=client, base_kwargs=_BASE_KWARGS, messages=_BASE_MESSAGES,
        succeeded_tools=[], user_id="tg:1",
    )
    assert create.call_args.kwargs["max_tokens"] == 768


@pytest.mark.asyncio
async def test_call_trims_history_to_current_turn():
    """Pass-through of previous user/assistant pairs would tax prompt
    eval for nothing — synthesis only cares about THIS turn."""
    valid_json = json.dumps({"outcome_lines": [], "context_lines": [{"text": "ok"}]})
    client, create = _make_client(valid_json)

    base = [
        {"role": "system", "content": "You are KycAI."},
        # ── prior turns (must be trimmed) ──
        {"role": "user", "content": "первый запрос"},
        {"role": "assistant", "content": "первый ответ"},
        {"role": "user", "content": "второй запрос"},
        {"role": "assistant", "content": "второй ответ"},
        # ── current turn (must be kept) ──
        {"role": "user", "content": "удали папку"},
        {
            "role": "assistant", "content": None,
            "tool_calls": [{"function": {"name": "cloud_delete"}}],
        },
        {"role": "tool", "name": "cloud_delete", "content": '{"ok": true}'},
    ]
    await run_guided_synthesis(
        client=client, base_kwargs=_BASE_KWARGS, messages=base,
        succeeded_tools=["cloud_delete"], user_id="tg:1",
    )
    msgs = create.call_args.kwargs["messages"]
    # System + last_user + assistant_call + tool_result = 4 minimum
    # (synthesis appends the contract addendum into system content, no
    # added message)
    assert len(msgs) == 4
    assert msgs[0]["role"] == "system"
    assert msgs[1]["role"] == "user"
    assert msgs[1]["content"] == "удали папку"
    # Earlier prior-turn user content must NOT appear anywhere
    joined = " ".join((m.get("content") or "") for m in msgs)
    assert "первый запрос" not in joined
    assert "второй запрос" not in joined


@pytest.mark.asyncio
async def test_call_extends_leading_system_message():
    """LiteLLM / vLLM reject system messages outside index 0 (observed
    2026-04-27 BadRequest 400). The runner must extend the EXISTING
    leading system message rather than appending a new one at the end."""
    valid_json = json.dumps({"outcome_lines": [], "context_lines": [{"text": "ok"}]})
    client, create = _make_client(valid_json)

    base = [
        {"role": "system", "content": "You are KycAI."},
        {"role": "user", "content": "удали папку"},
        {
            "role": "assistant", "content": None,
            "tool_calls": [{"function": {"name": "cloud_delete"}}],
        },
        {"role": "tool", "name": "cloud_delete", "content": '{"ok": true}'},
    ]
    await run_guided_synthesis(
        client=client, base_kwargs=_BASE_KWARGS, messages=base,
        succeeded_tools=["cloud_delete"], user_id="tg:1",
    )
    msgs = create.call_args.kwargs["messages"]
    # Length unchanged — addendum folded into existing system message
    assert len(msgs) == len(base)
    # Only system message is index 0
    system_indices = [i for i, m in enumerate(msgs) if m["role"] == "system"]
    assert system_indices == [0]
    # Original kept; addendum appended
    assert msgs[0]["content"].startswith("You are KycAI.")
    assert "SynthesisOutput" in msgs[0]["content"]
    assert "cloud_delete" in msgs[0]["content"]


@pytest.mark.asyncio
async def test_call_inserts_system_when_none_exists():
    """If somehow there is no leading system message, the runner
    inserts one at index 0 — never appends at the end."""
    valid_json = json.dumps({"outcome_lines": [], "context_lines": [{"text": "ok"}]})
    client, create = _make_client(valid_json)

    base = [{"role": "user", "content": "запусти"}]
    await run_guided_synthesis(
        client=client, base_kwargs=_BASE_KWARGS, messages=base,
        succeeded_tools=["micro_run"], user_id="tg:1",
    )
    msgs = create.call_args.kwargs["messages"]
    assert msgs[0]["role"] == "system"
    assert msgs[1]["role"] == "user"
    # Addendum present
    assert "SynthesisOutput" in msgs[0]["content"]
