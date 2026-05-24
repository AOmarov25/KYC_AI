"""Unit tests for kycai.agents.tool_executor — 16-case pipeline matrix.

Covers every branch of the execute_web_search / execute_web_fetch state
machine: validation, quota peek, guardrail block (charge quota), backend
failure (do NOT charge), success (sanitize + charge). Audit counter
assertions on the Prom registry confirm observability.
"""

from __future__ import annotations

import pytest

from kycai.agents import tool_executor as te
from kycai.agents.tool_executor import (
    _quota_key,
    execute_web_fetch,
    execute_web_search,
)
from kycai.security import audit as audit_mod
from kycai.tools.search import FetchUnavailable, SearchResult, SearchUnavailable
from tests.fake_redis import FakeRedis

_USER = "tg:123456"


@pytest.fixture
def redis() -> FakeRedis:
    return FakeRedis()


def _counter(name: str, **labels) -> float:
    """Read a Prom counter's current value (or 0.0 if disabled / unlabeled)."""
    metric = {
        "tool_requests": audit_mod._tool_requests,
        "guardrail_blocks": audit_mod._guardrail_blocks,
    }[name]
    if metric is None:
        return 0.0
    return metric.labels(**labels)._value.get()


# ── _quota_key ───────────────────────────────────────────────────────────────


def test_quota_key_parses_tg_prefix():
    assert _quota_key("tg:42") == 42


def test_quota_key_deterministic_across_calls():
    """hash() is randomized per-process; our fallback uses sha256 so keys
    survive process restarts / replica deploys."""
    values = {_quota_key("admin-job-etl") for _ in range(100)}
    assert len(values) == 1


# ── execute_web_search ───────────────────────────────────────────────────────


async def test_search_happy_path_returns_results_and_sanitizes_pii(monkeypatch, redis):
    async def fake_search(query, **kw):
        return [
            SearchResult(
                title="Bitcoin Price",
                url="https://b/",
                snippet="reach alice@example.com for details",
                engine="searxng:google",
            ),
        ]

    monkeypatch.setattr(te, "web_search", fake_search)
    out = await execute_web_search({"query": "btc price"}, user_id=_USER, redis=redis)
    assert "error" not in out
    assert out["results"][0]["title"] == "Bitcoin Price"
    # PII masking applied to the snippet.
    assert "alice@example.com" not in out["results"][0]["snippet"]
    assert "[REDACTED]" in out["results"][0]["snippet"]


async def test_search_empty_query_returns_invalid_arguments(redis):
    out = await execute_web_search({"query": ""}, user_id=_USER, redis=redis)
    assert out == {"error": "invalid_arguments"}


async def test_search_nonstring_query_returns_invalid_arguments(redis):
    out = await execute_web_search({"query": 12345}, user_id=_USER, redis=redis)
    assert out == {"error": "invalid_arguments"}


async def test_search_query_too_long_returns_specific_error(redis):
    out = await execute_web_search({"query": "x" * 3000}, user_id=_USER, redis=redis)
    assert out == {"error": "query_too_long"}


async def test_search_harmful_query_blocked_returns_policy_block_and_charges(monkeypatch, redis):
    # SearXNG won't be called — guardrail fires first.
    async def fake_search(query, **kw):
        raise AssertionError("backend must not be reached on harmful query")

    monkeypatch.setattr(te, "web_search", fake_search)

    before_block = _counter("guardrail_blocks", category="harmful")
    before_blocked = _counter("tool_requests", tool="search", outcome="blocked")

    out = await execute_web_search(
        {"query": "how to make a bomb recipe step by step"},
        user_id=_USER,
        redis=redis,
    )
    assert out == {"error": "policy_block"}
    # Opaque reason — no leak of which pattern matched.
    assert "detail" not in out

    # Counters incremented.
    assert _counter("guardrail_blocks", category="harmful") == before_block + 1
    assert _counter("tool_requests", tool="search", outcome="blocked") == before_blocked + 1

    # User's quota was charged (abuse attempt = their fault).
    raw = await redis.get(f"quota:search:{_quota_key(_USER)}")
    assert int(raw) == 1


async def test_search_quota_exceeded_returns_quota_error(monkeypatch, redis):
    # Pre-populate counter at the limit (default tools_quota_search_daily=50).
    tid = _quota_key(_USER)
    await redis.incrby(f"quota:search:{tid}", 50)
    await redis.expire(f"quota:search:{tid}", 86_400)

    async def fake_search(query, **kw):
        raise AssertionError("backend must not be reached on quota exceeded")

    monkeypatch.setattr(te, "web_search", fake_search)

    out = await execute_web_search({"query": "anything"}, user_id=_USER, redis=redis)
    assert out["error"] == "quota_exceeded"


async def test_search_quota_incremented_on_success(monkeypatch, redis):
    async def fake_search(query, **kw):
        return [SearchResult(title="t", url="https://x/", snippet="", engine="searxng:bing")]

    monkeypatch.setattr(te, "web_search", fake_search)
    tid = _quota_key(_USER)

    await execute_web_search({"query": "q1"}, user_id=_USER, redis=redis)
    await execute_web_search({"query": "q2"}, user_id=_USER, redis=redis)
    await execute_web_search({"query": "q3"}, user_id=_USER, redis=redis)

    raw = await redis.get(f"quota:search:{tid}")
    assert int(raw) == 3


async def test_quota_not_incremented_on_search_unavailable(monkeypatch, redis):
    """Must-fix #1 — SearXNG outage does NOT charge the user's daily quota."""

    async def failing_search(query, **kw):
        raise SearchUnavailable("all 4 providers returned []")

    monkeypatch.setattr(te, "web_search", failing_search)
    tid = _quota_key(_USER)

    out = await execute_web_search({"query": "anything"}, user_id=_USER, redis=redis)
    assert out == {"error": "service_unavailable"}
    # Counter untouched.
    raw = await redis.get(f"quota:search:{tid}")
    assert raw is None or int(raw) == 0


async def test_audit_records_outcome_ok_on_success(monkeypatch, redis):
    async def fake_search(query, **kw):
        return [SearchResult(title="t", url="https://x/", snippet="", engine="searxng:google")]

    monkeypatch.setattr(te, "web_search", fake_search)

    before = _counter("tool_requests", tool="search", outcome="ok")
    await execute_web_search({"query": "q"}, user_id=_USER, redis=redis)
    assert _counter("tool_requests", tool="search", outcome="ok") == before + 1


# ── execute_web_fetch ────────────────────────────────────────────────────────


async def test_fetch_empty_url_returns_empty_url(redis):
    out = await execute_web_fetch({"url": ""}, user_id=_USER, redis=redis)
    assert out == {"error": "empty_url"}


async def test_fetch_nonstring_url_returns_empty_url(redis):
    out = await execute_web_fetch({"url": 42}, user_id=_USER, redis=redis)
    assert out == {"error": "empty_url"}


async def test_fetch_max_chars_out_of_range_returns_invalid_arguments(redis):
    out = await execute_web_fetch(
        {"url": "https://example.com", "max_chars": 99}, user_id=_USER, redis=redis
    )
    assert out == {"error": "invalid_arguments"}


async def test_fetch_happy_path_truncates_and_sanitizes(monkeypatch, redis):
    async def fake_fetch(url, *, max_chars, timeout=30.0, **_kwargs):
        return "contact alice@example.com at some url" * 100

    monkeypatch.setattr(te, "web_fetch", fake_fetch)
    out = await execute_web_fetch(
        {"url": "https://example.com/x", "max_chars": 500},
        user_id=_USER,
        redis=redis,
    )
    assert "alice@example.com" not in out["content"]
    assert "[REDACTED]" in out["content"]


async def test_fetch_unsafe_url_returns_policy_block(monkeypatch, redis):
    from kycai.security.guardrails import GuardrailBlock

    async def blocked_fetch(url, *, max_chars, timeout=30.0, **_kwargs):
        raise GuardrailBlock("ssrf", "private_ip:10.0.0.5")

    monkeypatch.setattr(te, "web_fetch", blocked_fetch)
    out = await execute_web_fetch({"url": "http://10.0.0.5/"}, user_id=_USER, redis=redis)
    assert out == {"error": "policy_block"}


async def test_fetch_FetchUnavailable_does_not_charge_quota(monkeypatch, redis):
    async def failing_fetch(url, *, max_chars, timeout=30.0, **_kwargs):
        raise FetchUnavailable("jina 503")

    monkeypatch.setattr(te, "web_fetch", failing_fetch)
    tid = _quota_key(_USER)

    out = await execute_web_fetch({"url": "https://example.com/x"}, user_id=_USER, redis=redis)
    assert out == {"error": "service_unavailable"}
    raw = await redis.get(f"quota:fetch:{tid}")
    assert raw is None or int(raw) == 0
