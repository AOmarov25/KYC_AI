"""Chaos scenario 2 — all search providers fail simultaneously.

Verifies that when SearXNG + Brave + DDG + Tavily all return [] (the real
failure mode — each provider catches httpx.HTTPError internally and returns
an empty list):
1. web_search raises SearchUnavailable.
2. execute_web_search returns {"error": "service_unavailable"}.
3. The user's quota is NOT charged (peek_tool_quota called, increment_tool_usage NOT called).

Patch strategy: replace kycai.tools.search._PROVIDER_FUNCS with four
functions that all return [] (mimicking what the real providers do on failure),
then call the full executor so the quota accounting path is exercised intact.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from kycai.agents.tool_executor import execute_web_search
from kycai.tools.search import SearchUnavailable, web_search
from tests.fake_redis import FakeRedis

_USER = "tg:99"


@pytest.fixture
def redis() -> FakeRedis:
    return FakeRedis()


def _make_empty_provider(name: str):
    """Return an async coroutine that simulates a provider failure by returning []."""

    async def _empty(*_args, **_kwargs):
        # Real providers catch httpx.HTTPError internally and return [].
        # Patching at the _PROVIDER_FUNCS level mimics that end result.
        return []

    return _empty


_ALL_FAILING = {
    "searxng": _make_empty_provider("searxng"),
    "brave": _make_empty_provider("brave"),
    "ddg": _make_empty_provider("ddg"),
    "tavily": _make_empty_provider("tavily"),
}

_SEARCH_ARGS = {
    "query": "chaos test query",
    "max_results": 5,
}


# ── web_search unit tests ─────────────────────────────────────────────────────


async def test_web_search_raises_search_unavailable_when_all_providers_fail():
    """web_search must raise SearchUnavailable when every provider throws."""
    import kycai.tools.search as _search_mod

    with patch.object(_search_mod, "_PROVIDER_FUNCS", _ALL_FAILING):
        with pytest.raises(SearchUnavailable) as exc_info:
            await web_search("test query")

    assert "all providers failed" in str(exc_info.value).lower()


async def test_web_search_unavailable_message_names_query():
    """The SearchUnavailable error message must include the original query."""
    import kycai.tools.search as _search_mod

    query = "unique-chaos-query-string"
    with patch.object(_search_mod, "_PROVIDER_FUNCS", _ALL_FAILING):
        with pytest.raises(SearchUnavailable) as exc_info:
            await web_search(query)

    assert query in str(exc_info.value), "error message should include the query for debugging"


# ── execute_web_search quota-accounting tests ────────────────────────────────


async def test_execute_web_search_returns_service_unavailable_on_all_provider_failures(redis):
    """execute_web_search wraps SearchUnavailable → {"error": "service_unavailable"}."""
    import kycai.tools.search as _search_mod

    with patch.object(_search_mod, "_PROVIDER_FUNCS", _ALL_FAILING):
        result = await execute_web_search(_SEARCH_ARGS, user_id=_USER, redis=redis)

    assert result.get("error") == "service_unavailable", (
        f"expected service_unavailable, got: {result}"
    )


async def test_quota_not_charged_on_backend_failure(redis):
    """Backend failure must NOT increment the quota counter.

    The quota peek must run (so the guard is not bypassed), but the
    increment must never fire when the backend returns a failure.
    """
    import kycai.tools.search as _search_mod
    import kycai.agents.tool_executor as _te

    peek_calls: list[tuple] = []
    inc_calls: list[tuple] = []

    original_peek = _te.peek_tool_quota
    original_inc = _te.increment_tool_usage

    async def tracking_peek(redis_arg, tid, tool):
        peek_calls.append((tid, tool))
        return await original_peek(redis_arg, tid, tool)

    async def tracking_inc(redis_arg, tid, tool, cost=1):
        inc_calls.append((tid, tool))
        return await original_inc(redis_arg, tid, tool, cost)

    with (
        patch.object(_search_mod, "_PROVIDER_FUNCS", _ALL_FAILING),
        patch.object(_te, "peek_tool_quota", side_effect=tracking_peek),
        patch.object(_te, "increment_tool_usage", side_effect=tracking_inc),
    ):
        result = await execute_web_search(_SEARCH_ARGS, user_id=_USER, redis=redis)

    assert result.get("error") == "service_unavailable"
    assert len(peek_calls) >= 1, "peek_tool_quota must be called (quota guard active)"
    assert len(inc_calls) == 0, (
        "increment_tool_usage must NOT be called on backend failure — "
        f"got {len(inc_calls)} calls: {inc_calls}"
    )


async def test_quota_is_charged_on_success(redis):
    """Baseline: a successful search DOES charge the quota (control test)."""
    import kycai.tools.search as _search_mod
    import kycai.agents.tool_executor as _te
    from kycai.tools.search import SearchResult

    inc_calls: list[tuple] = []
    original_inc = _te.increment_tool_usage

    async def tracking_inc(redis_arg, tid, tool, cost=1):
        inc_calls.append((tid, tool))
        return await original_inc(redis_arg, tid, tool, cost)

    async def _one_result(*_a, **_kw):
        return [SearchResult(title="T", url="https://example.com", snippet="s", engine="ddg")]

    working_providers = {
        "searxng": _one_result,
        "brave": _one_result,
        "ddg": _one_result,
        "tavily": _one_result,
    }

    with (
        patch.object(_search_mod, "_PROVIDER_FUNCS", working_providers),
        patch.object(_te, "increment_tool_usage", side_effect=tracking_inc),
    ):
        result = await execute_web_search(_SEARCH_ARGS, user_id=_USER, redis=redis)

    assert result.get("error") is None, f"unexpected error on success: {result}"
    assert len(inc_calls) == 1, (
        f"increment_tool_usage must be called exactly once on success, got {inc_calls}"
    )


async def test_partial_provider_failure_still_succeeds_if_one_provider_wins(redis):
    """If first three providers return [] but the fourth returns results, no error."""
    import kycai.tools.search as _search_mod
    from kycai.tools.search import SearchResult

    async def _empty(*_a, **_kw):
        # Simulates provider failure (returns [] as real providers do on error).
        return []

    async def _tavily_ok(*_a, **_kw):
        return [SearchResult(title="T", url="https://tavily.com/r", snippet="ok", engine="tavily")]

    partially_failing = {
        "searxng": _empty,
        "brave": _empty,
        "ddg": _empty,
        "tavily": _tavily_ok,
    }

    with patch.object(_search_mod, "_PROVIDER_FUNCS", partially_failing):
        result = await execute_web_search(_SEARCH_ARGS, user_id=_USER, redis=redis)

    assert result.get("error") is None, f"should succeed when one provider works: {result}"
    assert len(result.get("results", [])) >= 1
