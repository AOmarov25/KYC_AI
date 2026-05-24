"""Unit tests for Phase B.2 AutoRouterHook extension:

- rule fast-path loading + matching + strict/soft handling
- arch-router classifier backend + output parsing
- backend picker (bge-m3 / arch-router / hybrid) + admin-canary
- end-to-end integration through async_pre_call_hook

These tests complement the Phase 7C tests in test_auto_router_hook.py
(which stay green — Phase B.2 preserves all Phase 7C paths).
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kycai.routing.auto_router_hook import (
    AutoRouterHook,
    Rule,
    _parse_arch_router_category,
    load_rules,
    rule_match,
)


# ── helpers ──────────────────────────────────────────────────────────────────


def _write_rules(tmp: Path, body: str) -> Path:
    path = tmp / "rules.yaml"
    path.write_text(body, encoding="utf-8")
    return path


def _key(tier: str | None = "free", *, tid: int | None = None) -> MagicMock:
    mock = MagicMock()
    mock.metadata = {"tier": tier} if tier else {}
    if tid is not None:
        mock.metadata["telegram_id"] = tid
    mock.user_role = None
    return mock


# ── load_rules + rule_match ──────────────────────────────────────────────────


def test_load_rules_missing_file_returns_empty(tmp_path):
    # Non-existent path → empty list, no exception, no crash.
    assert load_rules(tmp_path / "nope.yaml") == []


def test_load_rules_empty_yaml_returns_empty(tmp_path):
    path = _write_rules(tmp_path, "")
    assert load_rules(path) == []


def test_load_rules_malformed_yaml_returns_empty(tmp_path):
    path = _write_rules(tmp_path, "rules: [unclosed")
    assert load_rules(path) == []


def test_load_rules_skips_entries_with_unknown_category(tmp_path):
    body = """rules:
  - pattern: "^hi"
    category: nonexistent
    strict: true
    description: bad_category
  - pattern: "^hello"
    category: chat
    strict: true
    description: valid
"""
    path = _write_rules(tmp_path, body)
    loaded = load_rules(path)
    assert len(loaded) == 1
    assert loaded[0][0].description == "valid"


def test_load_rules_skips_invalid_regex(tmp_path):
    body = """rules:
  - pattern: "[unclosed"
    category: chat
    strict: true
    description: bad_regex
  - pattern: "^ok$"
    category: chat
    strict: true
    description: good_regex
"""
    path = _write_rules(tmp_path, body)
    loaded = load_rules(path)
    assert len(loaded) == 1
    assert loaded[0][0].description == "good_regex"


def test_load_rules_parses_all_optional_fields(tmp_path):
    body = """rules:
  - pattern: "^weather"
    category: chat
    strict: true
    description: w
    force_tool: weather_fetch
    prefer_tool: ignored
"""
    path = _write_rules(tmp_path, body)
    loaded = load_rules(path)
    assert len(loaded) == 1
    rule, _compiled = loaded[0]
    assert rule.force_tool == "weather_fetch"
    assert rule.prefer_tool == "ignored"
    assert rule.strict is True


def test_rule_match_first_hit_wins(tmp_path):
    body = """rules:
  - pattern: "^hello"
    category: chat
    strict: true
    description: first
  - pattern: "^hello world"
    category: reasoning
    strict: true
    description: second
"""
    path = _write_rules(tmp_path, body)
    loaded = load_rules(path)
    hit = rule_match("hello world, please", loaded)
    assert hit is not None
    # Declaration order — first rule wins even though the second is more specific.
    assert hit.rule.description == "first"


def test_rule_match_miss_returns_none(tmp_path):
    body = """rules:
  - pattern: "^very-specific-phrase"
    category: chat
    strict: true
    description: x
"""
    path = _write_rules(tmp_path, body)
    loaded = load_rules(path)
    assert rule_match("totally different query", loaded) is None


def test_rule_match_case_insensitive(tmp_path):
    body = """rules:
  - pattern: "WEATHER"
    category: chat
    strict: true
    description: w
"""
    path = _write_rules(tmp_path, body)
    loaded = load_rules(path)
    assert rule_match("what's the weather", loaded) is not None
    assert rule_match("какая weather", loaded) is not None


# ── shipped rules file loads cleanly ───────────────────────────────────────


def test_shipped_rules_yaml_loads():
    """Guard against syntax errors in the shipped rules file."""
    shipped = Path("/opt/kyc/deployment/routing/rules.yaml")
    if not shipped.exists():  # pragma: no cover — dev checkout without file
        pytest.skip("shipped rules.yaml missing")
    loaded = load_rules(shipped)
    assert len(loaded) >= 10, f"expected ≥10 shipped rules, got {len(loaded)}"
    # At least one strict and one soft rule.
    assert any(r.strict for r, _ in loaded)
    assert any(not r.strict for r, _ in loaded)


# ── arch-router output parser ──────────────────────────────────────────────


def test_parse_arch_router_bare_category():
    assert _parse_arch_router_category("reasoning") == "reasoning"
    assert _parse_arch_router_category("code") == "code"
    assert _parse_arch_router_category("chat") == "chat"


def test_parse_arch_router_alias():
    assert _parse_arch_router_category("kus-reasoning") == "reasoning"
    assert _parse_arch_router_category("kus-coder") == "code"
    assert _parse_arch_router_category("kus-chat") == "chat"


def test_parse_arch_router_trailing_punctuation():
    assert _parse_arch_router_category("reasoning.") == "reasoning"
    assert _parse_arch_router_category('"code"') == "code"


def test_parse_arch_router_uppercase():
    assert _parse_arch_router_category("REASONING") == "reasoning"


def test_parse_arch_router_empty_or_garbage_returns_none():
    assert _parse_arch_router_category("") is None
    assert _parse_arch_router_category("   ") is None
    assert _parse_arch_router_category("I think this is about AI") is None


# ── hook: rule fast-path end-to-end ────────────────────────────────────────


@pytest.fixture
def hook_with_shipped_rules():
    return AutoRouterHook()


async def test_strict_rule_hit_bypasses_classifier(hook_with_shipped_rules):
    """Greeting triggers the strict 'greetings' rule → kus-chat without
    the classifier being called."""
    data = {
        "model": "kus-auto",
        "messages": [{"role": "user", "content": "привет, как дела?"}],
    }
    # If the classifier IS called, the test should fail loudly.
    with patch.object(
        hook_with_shipped_rules,
        "_classify",
        AsyncMock(return_value=("code", 0.99)),
    ) as spy, patch.object(
        hook_with_shipped_rules,
        "_arch_router_classify",
        AsyncMock(return_value=("code", 0.99)),
    ):
        out = await hook_with_shipped_rules.async_pre_call_hook(
            _key("chat_50"), None, data, "acompletion"
        )
    assert out["model"] == "kus-chat"
    spy.assert_not_awaited()
    ar = out["metadata"]["auto_routing"]
    assert ar["effective_backend"] == "rule-strict"
    assert ar["rule_description"] == "greetings"
    assert ar["rule_strict"] is True


async def test_strict_rule_weather_surfaces_force_tool(hook_with_shipped_rules):
    data = {
        "model": "kus-auto",
        "messages": [{"role": "user", "content": "какая погода в Москве?"}],
    }
    with patch.object(
        hook_with_shipped_rules,
        "_classify",
        AsyncMock(return_value=("chat", 0.9)),
    ):
        out = await hook_with_shipped_rules.async_pre_call_hook(
            _key("chat_50"), None, data, "acompletion"
        )
    ar = out["metadata"]["auto_routing"]
    assert ar["rule_description"] == "weather_query"
    assert ar["force_tool"] == "weather_fetch"


async def test_soft_rule_overridden_by_classifier(hook_with_shipped_rules):
    """`(мои заметки)` is a soft rule → classifier can override."""
    data = {
        "model": "kus-auto",
        "messages": [{"role": "user", "content": "расскажи про мои заметки"}],
    }
    with patch.object(
        hook_with_shipped_rules,
        "_classify",
        AsyncMock(return_value=("chat", 0.95)),
    ) as spy:
        out = await hook_with_shipped_rules.async_pre_call_hook(
            _key("chat_50"), None, data, "acompletion"
        )
    spy.assert_awaited_once()  # soft rule does not skip classifier
    ar = out["metadata"]["auto_routing"]
    # Classifier said chat → beats soft rule's reasoning preference.
    assert ar["final_category"] == "chat"
    assert ar["rule_strict"] is False


async def test_rule_miss_falls_through_to_bge_m3(hook_with_shipped_rules):
    data = {
        "model": "kus-auto",
        "messages": [
            {
                "role": "user",
                "content": "расскажи подробно про термодинамику систем",
            }
        ],
    }
    with patch.object(
        hook_with_shipped_rules,
        "_classify",
        AsyncMock(return_value=("reasoning", 0.88)),
    ) as spy:
        out = await hook_with_shipped_rules.async_pre_call_hook(
            _key("chat_50"), None, data, "acompletion"
        )
    spy.assert_awaited_once()
    ar = out["metadata"]["auto_routing"]
    # Phase B.2 backend label: ``ROUTER_BACKEND=bge-m3-escalate`` (the
    # current default) reports ``bge-m3-escalate-direct`` when bge-m3
    # alone hit the threshold and Arch-Router was not consulted; the
    # label is ``bge-m3`` only under the legacy ``ROUTER_BACKEND=bge-m3``
    # configuration. Either acceptable for "rule miss → classifier".
    assert ar["effective_backend"] in {"bge-m3", "bge-m3-escalate-direct"}
    assert ar["rule_description"] is None


# ── hook: backend picker / admin-canary ────────────────────────────────────


@pytest.fixture
def hook_admin_canary(monkeypatch):
    # Construct a hook that canary-enables hybrid for tid=42.
    monkeypatch.setenv("ROUTER_BACKEND", "bge-m3")
    monkeypatch.setenv("ROUTER_ADMIN_TIDS", "42")
    monkeypatch.setenv("ROUTER_ADMIN_BACKEND", "hybrid")
    return AutoRouterHook()


def test_pick_backend_respects_admin_canary(hook_admin_canary):
    admin = _key("chat_50", tid=42)
    user = _key("chat_50", tid=7)
    assert hook_admin_canary._pick_backend(admin) == "hybrid"
    assert hook_admin_canary._pick_backend(user) == "bge-m3"


def test_pick_backend_admin_without_tid_gets_default(hook_admin_canary):
    no_tid = _key("chat_50")  # no telegram_id in metadata
    assert hook_admin_canary._pick_backend(no_tid) == "bge-m3"


async def test_hybrid_falls_back_to_bge_m3_on_arch_failure(hook_admin_canary):
    with patch.object(
        hook_admin_canary,
        "_arch_router_classify",
        AsyncMock(return_value=(None, 0.0)),
    ) as arch_spy, patch.object(
        hook_admin_canary,
        "_classify",
        AsyncMock(return_value=("reasoning", 0.9)),
    ) as bge_spy:
        category, conf, backend = await hook_admin_canary._classify_with_backend(
            "non-matching query about algorithms", "hybrid"
        )
    arch_spy.assert_awaited_once()
    bge_spy.assert_awaited_once()
    assert category == "reasoning"
    assert backend == "bge-m3-fallback"


async def test_hybrid_uses_arch_when_successful(hook_admin_canary):
    with patch.object(
        hook_admin_canary,
        "_arch_router_classify",
        AsyncMock(return_value=("code", 1.0)),
    ) as arch_spy, patch.object(
        hook_admin_canary,
        "_classify",
        AsyncMock(return_value=("chat", 0.9)),
    ) as bge_spy:
        category, _conf, backend = await hook_admin_canary._classify_with_backend(
            "write me a python function", "hybrid"
        )
    arch_spy.assert_awaited_once()
    bge_spy.assert_not_awaited()
    assert category == "code"
    assert backend == "arch-router"


async def test_arch_router_backend_uses_arch_only(hook_admin_canary):
    with patch.object(
        hook_admin_canary,
        "_arch_router_classify",
        AsyncMock(return_value=("reasoning", 1.0)),
    ) as arch_spy, patch.object(
        hook_admin_canary,
        "_classify",
        AsyncMock(return_value=("chat", 0.9)),
    ) as bge_spy:
        category, _conf, backend = await hook_admin_canary._classify_with_backend(
            "prove the pythagorean theorem", "arch-router"
        )
    arch_spy.assert_awaited_once()
    bge_spy.assert_not_awaited()
    assert backend == "arch-router"


# ── tier enforcement still wins over rules ────────────────────────────────


async def test_strict_code_rule_on_free_tier_downgrades_to_chat(
    hook_with_shipped_rules,
):
    """A fenced code block hits the strict 'code' rule, but the free
    tier doesn't allow code — tier enforcement must still downgrade to
    chat. Rules never bypass tier."""
    data = {
        "model": "kus-auto",
        "messages": [
            {
                "role": "user",
                "content": "```python\nprint('hi')\n```",
            }
        ],
    }
    out = await hook_with_shipped_rules.async_pre_call_hook(
        _key("free"), None, data, "acompletion"
    )
    assert out["model"] == "kus-chat"  # downgraded
    ar = out["metadata"]["auto_routing"]
    assert ar["downgraded"] is True
    assert ar["classified"] == "code"
    assert ar["final_category"] == "chat"
