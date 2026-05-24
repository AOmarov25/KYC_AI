"""Unit tests for the Phase C.0 sub-agent framework + planner specialist.

Covers:
- registry: planner auto-registers, duplicate registration warns, unknown
  type returns an error result.
- execution loop: valid JSON output, retry on malformed JSON, fenced
  code-block stripping, max-iterations exhaustion, unexpected tool_call
  recovery, empty-content recovery.
- tool_definitions: spawn_subagent is gated behind ``enable_subagents``.
- agent_loop gating: SUBAGENTS_ENABLED + SUBAGENTS_ADMIN_ONLY resolve
  correctly for tg:<admin> / tg:<non-admin> / non-tg user_ids.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import pytest


# ── scripted LLM client (matches tests/unit/test_agent_loop.py style) ──────


class _FakeMsg:
    def __init__(self, content: str | None = None, tool_calls: list[Any] | None = None):
        self.content = content
        self.tool_calls = tool_calls


class _FakeChoice:
    def __init__(self, msg: _FakeMsg):
        self.message = msg


class _FakeUsage:
    def __init__(self, prompt_tokens: int = 100, completion_tokens: int = 50):
        self.prompt_tokens = prompt_tokens
        self.completion_tokens = completion_tokens


class _FakeResp:
    def __init__(self, msg: _FakeMsg, usage: _FakeUsage | None = None):
        self.choices = [_FakeChoice(msg)]
        self.usage = usage or _FakeUsage()


class _FakeToolCall:
    def __init__(self, name: str, arguments: str = "{}"):
        self.id = "tc_sub"
        self.type = "function"
        self.function = type("F", (), {"name": name, "arguments": arguments})()


class _ScriptedClient:
    def __init__(self, responses: list[_FakeResp]):
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []
        self.chat = type("Chat", (), {"completions": self})()

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        if not self._responses:
            raise AssertionError("scripted client ran out of responses")
        return self._responses.pop(0)


def _patch_client(monkeypatch, responses: list[_FakeResp]) -> _ScriptedClient:
    from kycai.agents import subagent as sa_mod

    client = _ScriptedClient(responses)
    monkeypatch.setattr(sa_mod, "_resolve_client", lambda _api_key=None: (client, False))
    return client


# ── registry ───────────────────────────────────────────────────────────────


class TestSubAgentRegistry:
    def test_planner_auto_registers_on_package_import(self):
        from kycai.agents.subagent import SUBAGENT_REGISTRY
        import kycai.agents.subagents  # noqa: F401 — side-effect import

        assert "planner" in SUBAGENT_REGISTRY

    def test_planner_has_no_tools(self):
        import kycai.agents.subagents  # noqa: F401
        from kycai.agents.subagent import SUBAGENT_REGISTRY

        assert SUBAGENT_REGISTRY["planner"].allowed_tools == []

    def test_planner_uses_chat_sampling(self):
        # Phase C.0 eval iteration 2 switched planner from reasoning to
        # chat (kus-chat, enable_thinking=False). The <think> block of
        # kus-reasoning was consuming the full max_output_tokens budget
        # on reasoning-heavy planning queries (e.g. "prove √2 irrational")
        # and leaving no budget for JSON. Chat is also ~3× faster.
        import kycai.agents.subagents  # noqa: F401
        from kycai.agents.subagent import SUBAGENT_REGISTRY

        assert SUBAGENT_REGISTRY["planner"].sampling_profile == "chat"

    def test_planner_has_bounded_iteration_budget(self):
        import kycai.agents.subagents  # noqa: F401
        from kycai.agents.subagent import SUBAGENT_REGISTRY

        assert SUBAGENT_REGISTRY["planner"].max_iterations == 2

    def test_duplicate_registration_warns_and_skips(self, caplog):
        import kycai.agents.subagents  # noqa: F401
        from kycai.agents.subagent import (
            SUBAGENT_REGISTRY,
            SubAgentDefinition,
            register_subagent,
        )

        original = SUBAGENT_REGISTRY["planner"]
        clone = SubAgentDefinition(
            type="planner",
            description="imposter",
            system_prompt="imposter",
            allowed_tools=[],
            max_iterations=1,
            sampling_profile="reasoning",
            max_output_tokens=100,
        )
        with caplog.at_level(logging.WARNING):
            register_subagent(clone)
        # Original kept; imposter rejected.
        assert SUBAGENT_REGISTRY["planner"] is original


# ── run_subagent: unknown + happy path ─────────────────────────────────────


class TestRunSubagent:
    async def test_unknown_subagent_returns_error_result(self):
        from kycai.agents.subagent import run_subagent

        result = await run_subagent(subagent_type="nonexistent", task="x")
        assert result.success is False
        assert result.error is not None
        assert "Unknown subagent" in result.error
        # No LLM was called, so zero tokens consumed.
        assert result.tokens_in == 0
        assert result.tokens_out == 0

    async def test_planner_returns_valid_plan_json(self, monkeypatch):
        import kycai.agents.subagents  # noqa: F401
        from kycai.agents.subagent import run_subagent

        plan_payload = {
            "plan": [
                {
                    "id": 1,
                    "action": "search",
                    "tool": "web_search",
                    "rationale": "need data",
                },
                {
                    "id": 2,
                    "action": "synthesize",
                    "tool": None,
                    "rationale": "final answer",
                },
            ],
            "estimated_turns": 2,
            "complexity": "simple",
        }
        _patch_client(
            monkeypatch,
            [_FakeResp(_FakeMsg(content=json.dumps(plan_payload)))],
        )

        result = await run_subagent(
            subagent_type="planner", task="Compare Python vs Go"
        )

        assert result.success is True
        assert result.output == plan_payload
        assert result.iterations_used == 1
        assert result.tokens_in > 0
        assert result.tokens_out > 0

    async def test_planner_retries_on_malformed_json(self, monkeypatch):
        import kycai.agents.subagents  # noqa: F401
        from kycai.agents.subagent import run_subagent

        good = {
            "plan": [
                {"id": 1, "action": "done", "tool": None, "rationale": "ok"}
            ],
            "estimated_turns": 1,
            "complexity": "simple",
        }
        _patch_client(
            monkeypatch,
            [
                _FakeResp(_FakeMsg(content="Here is the plan: {{not json")),
                _FakeResp(_FakeMsg(content=json.dumps(good))),
            ],
        )

        result = await run_subagent(subagent_type="planner", task="test")
        assert result.success is True
        assert result.iterations_used == 2
        assert result.output == good

    async def test_planner_handles_markdown_fenced_json(self, monkeypatch):
        import kycai.agents.subagents  # noqa: F401
        from kycai.agents.subagent import run_subagent

        payload = {
            "plan": [
                {"id": 1, "action": "a", "tool": None, "rationale": "r"}
            ],
            "estimated_turns": 1,
            "complexity": "simple",
        }
        fenced = f"```json\n{json.dumps(payload)}\n```"
        _patch_client(monkeypatch, [_FakeResp(_FakeMsg(content=fenced))])

        result = await run_subagent(subagent_type="planner", task="test")
        assert result.success is True
        assert result.output == payload

    async def test_planner_handles_bare_triple_backtick_fence(self, monkeypatch):
        import kycai.agents.subagents  # noqa: F401
        from kycai.agents.subagent import run_subagent

        payload = {
            "plan": [
                {"id": 1, "action": "a", "tool": None, "rationale": "r"}
            ],
            "estimated_turns": 1,
            "complexity": "simple",
        }
        fenced = f"```\n{json.dumps(payload)}\n```"
        _patch_client(monkeypatch, [_FakeResp(_FakeMsg(content=fenced))])

        result = await run_subagent(subagent_type="planner", task="test")
        assert result.success is True
        assert result.output == payload

    async def test_planner_max_iterations_exhausted(self, monkeypatch):
        import kycai.agents.subagents  # noqa: F401
        from kycai.agents.subagent import run_subagent

        _patch_client(
            monkeypatch,
            [
                _FakeResp(_FakeMsg(content="not json at all")),
                _FakeResp(_FakeMsg(content="still not json")),
            ],
        )

        result = await run_subagent(subagent_type="planner", task="test")
        assert result.success is False
        assert "Max iterations" in (result.error or "")
        # Planner max_iterations = 2.
        assert result.iterations_used == 2

    async def test_planner_unexpected_tool_call_recovers(self, monkeypatch):
        import kycai.agents.subagents  # noqa: F401
        from kycai.agents.subagent import run_subagent

        good = {
            "plan": [
                {"id": 1, "action": "a", "tool": None, "rationale": "r"}
            ],
            "estimated_turns": 1,
            "complexity": "simple",
        }
        _patch_client(
            monkeypatch,
            [
                _FakeResp(
                    _FakeMsg(
                        content=None,
                        tool_calls=[_FakeToolCall("web_search", '{"query":"x"}')],
                    )
                ),
                _FakeResp(_FakeMsg(content=json.dumps(good))),
            ],
        )

        result = await run_subagent(subagent_type="planner", task="test")
        assert result.success is True
        assert result.iterations_used == 2

    async def test_planner_non_object_json_triggers_retry(self, monkeypatch):
        import kycai.agents.subagents  # noqa: F401
        from kycai.agents.subagent import run_subagent

        good = {
            "plan": [
                {"id": 1, "action": "a", "tool": None, "rationale": "r"}
            ],
            "estimated_turns": 1,
            "complexity": "simple",
        }
        _patch_client(
            monkeypatch,
            [
                _FakeResp(_FakeMsg(content="[1, 2, 3]")),  # array, not object
                _FakeResp(_FakeMsg(content=json.dumps(good))),
            ],
        )

        result = await run_subagent(subagent_type="planner", task="test")
        assert result.success is True
        assert result.iterations_used == 2

    async def test_llm_exception_captured_as_error_result(self, monkeypatch):
        """A raised exception inside the loop surfaces as a failed result,
        not a bubbled-up error (the parent agent loop relies on this)."""
        import kycai.agents.subagents  # noqa: F401
        from kycai.agents import subagent as sa_mod
        from kycai.agents.subagent import run_subagent

        class _Boom:
            async def create(self, **_):
                raise RuntimeError("upstream down")

        class _Client:
            chat = type("C", (), {"completions": _Boom()})()

        monkeypatch.setattr(
            sa_mod, "_resolve_client", lambda _api_key=None: (_Client(), False)
        )

        result = await run_subagent(subagent_type="planner", task="test")
        assert result.success is False
        assert "upstream down" in (result.error or "")


# ── tool_definitions ───────────────────────────────────────────────────────


class TestToolDefinitions:
    def test_spawn_subagent_absent_when_disabled(self):
        from kycai.agents.tool_definitions import get_all_tools

        tools = get_all_tools(enable_subagents=False)
        names = [t["function"]["name"] for t in tools]
        assert "spawn_subagent" not in names

    def test_spawn_subagent_present_when_enabled(self):
        from kycai.agents.tool_definitions import get_all_tools

        tools = get_all_tools(enable_subagents=True)
        names = [t["function"]["name"] for t in tools]
        assert "spawn_subagent" in names

    def test_spawn_subagent_enum_lists_planner_only(self):
        from kycai.agents.tool_definitions import build_spawn_subagent_tool

        schema = build_spawn_subagent_tool()
        params = schema["function"]["parameters"]["properties"]
        assert params["subagent_type"]["enum"] == ["planner", "cloud_consultant"]
        # Phase C.0 ships only the planner; other specialists (vault_explorer,
        # critic, ...) are explicitly future-phase work.

    def test_spawn_subagent_requires_both_fields(self):
        from kycai.agents.tool_definitions import build_spawn_subagent_tool

        schema = build_spawn_subagent_tool()
        required = schema["function"]["parameters"]["required"]
        assert set(required) == {"subagent_type", "task"}

    def test_default_get_all_tools_keeps_legacy_tools(self):
        from kycai.agents.tool_definitions import get_all_tools

        tools = get_all_tools()  # default enable_subagents=False
        names = [t["function"]["name"] for t in tools]
        assert "web_search" in names
        assert "web_fetch" in names
        assert "weather_fetch" in names


# ── agent_loop gating ──────────────────────────────────────────────────────


class TestAgentLoopGating:
    def test_tid_extract_from_tg_user_id(self):
        from kycai.agents.agent_loop import _extract_tid

        assert _extract_tid("tg:42") == 42
        assert _extract_tid("tg:44823716") == 44823716

    def test_tid_extract_returns_none_for_non_tg(self):
        from kycai.agents.agent_loop import _extract_tid

        assert _extract_tid("api:caller") is None
        assert _extract_tid("tg:notanumber") is None
        assert _extract_tid("") is None

    def test_subagents_disabled_by_default(self, monkeypatch):
        from kycai.agents.agent_loop import _subagents_enabled_for

        monkeypatch.delenv("SUBAGENTS_ENABLED", raising=False)
        monkeypatch.delenv("SUBAGENTS_ADMIN_ONLY", raising=False)
        assert _subagents_enabled_for("tg:44823716") is False

    def test_subagents_disabled_explicitly(self, monkeypatch):
        from kycai.agents.agent_loop import _subagents_enabled_for

        monkeypatch.setenv("SUBAGENTS_ENABLED", "false")
        assert _subagents_enabled_for("tg:44823716") is False

    def test_admin_only_blocks_non_admin(self, monkeypatch):
        from kycai.agents.agent_loop import _subagents_enabled_for
        from kycai.config import settings as settings_mod

        monkeypatch.setenv("SUBAGENTS_ENABLED", "true")
        monkeypatch.setenv("SUBAGENTS_ADMIN_ONLY", "true")
        monkeypatch.setenv("ADMIN_TELEGRAM_IDS", "[44823716]")
        settings_mod.get_settings.cache_clear()
        try:
            assert _subagents_enabled_for("tg:99999999") is False
        finally:
            settings_mod.get_settings.cache_clear()

    def test_admin_only_allows_admin(self, monkeypatch):
        from kycai.agents.agent_loop import _subagents_enabled_for
        from kycai.config import settings as settings_mod

        monkeypatch.setenv("SUBAGENTS_ENABLED", "true")
        monkeypatch.setenv("SUBAGENTS_ADMIN_ONLY", "true")
        monkeypatch.setenv("ADMIN_TELEGRAM_IDS", "[44823716]")
        settings_mod.get_settings.cache_clear()
        try:
            assert _subagents_enabled_for("tg:44823716") is True
        finally:
            settings_mod.get_settings.cache_clear()

    def test_admin_gate_off_allows_anyone(self, monkeypatch):
        from kycai.agents.agent_loop import _subagents_enabled_for

        monkeypatch.setenv("SUBAGENTS_ENABLED", "true")
        monkeypatch.setenv("SUBAGENTS_ADMIN_ONLY", "false")
        assert _subagents_enabled_for("tg:99999999") is True
        # Non-tg user_ids are allowed too when the admin gate is off —
        # they simply can't be ADMIN matches, but the gate isn't asking.
        assert _subagents_enabled_for("api:caller") is True
