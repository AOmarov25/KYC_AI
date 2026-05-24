"""Chaos scenario 3 — web_fetch all-tier cascade failure + agent_loop dedup.

Part A: All three fetch tiers (trafilatura, crawl4ai, readerlm) raise, and
        no JINA_API_KEY is set. Verify:
        - web_fetch raises FetchUnavailable.
        - The FetchUnavailable error message names all three failed tiers.
        - execute_web_fetch returns {"error": "service_unavailable"}.

Part B: agent_loop dedup prevents infinite retry on the same URL.
        When the model tries to call web_fetch twice with the same URL,
        the second attempt returns {"error": "duplicate_call"} without
        invoking the real executor.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from kycai.agents import agent_loop as al
from kycai.agents.agent_loop import handle_tooled_conversation
from kycai.tools.search import FetchUnavailable
from tests.fake_redis import FakeRedis

_USER = "tg:55"

_FETCH_ARGS = {
    "url": "https://example.com/page",
    "max_chars": 20_000,
}


@pytest.fixture
def redis() -> FakeRedis:
    return FakeRedis()


# ── helpers — scripted agent loop client ─────────────────────────────────────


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


def _patch_client(monkeypatch, responses):
    resps = list(responses)

    class _ScriptedClient:
        class chat:
            class completions:
                @staticmethod
                async def create(**_kw):
                    if not resps:
                        raise AssertionError("scripted client ran out of responses")
                    return resps.pop(0)

    monkeypatch.setattr(al, "_resolve_client", lambda _k=None: (_ScriptedClient, False))


# ── Part A: FetchUnavailable propagation ─────────────────────────────────────


async def test_web_fetch_raises_fetch_unavailable_when_all_tiers_fail():
    """web_fetch must raise FetchUnavailable after all three local tiers fail."""
    import kycai.tools.search as _search_mod

    async def _traf_fail(url, *, timeout, proxy):
        raise FetchUnavailable("trafilatura extraction empty")

    async def _c4ai_fail(url, *, timeout):
        from kycai.tools.crawl4ai_client import Crawl4AIError
        raise Crawl4AIError("crawl4ai: browser timeout")

    async def _rlm_fail(raw_html, *, timeout):
        from kycai.tools.readerlm_client import ReaderLMError
        raise ReaderLMError("readerlm: model returned empty")

    # Patch at source rather than httpx so we don't have to mock a full
    # HTTP server; each tier's dedicated exception class is used.
    # Also patch is_safe_url to avoid real DNS lookups in tests.
    async def _safe_url_noop(url):
        pass  # Allow all URLs in chaos tests — no real network.

    with (
        patch.object(_search_mod, "_fetch_via_trafilatura", _traf_fail),
        patch("kycai.tools.crawl4ai_client.fetch_markdown", _c4ai_fail),
        patch("kycai.tools.readerlm_client.html_to_markdown", _rlm_fail),
        patch("kycai.tools.search.is_safe_url", _safe_url_noop),
        patch("kycai.tools.search.get_settings") as mock_settings,
    ):
        mock_settings.return_value = SimpleNamespace(
            jina_api_key=None,
            telegram_proxy_url=None,
        )
        with pytest.raises(FetchUnavailable) as exc_info:
            from kycai.tools.search import web_fetch
            await web_fetch("https://example.com/page")

    error_text = str(exc_info.value).lower()
    assert "trafilatura" in error_text, "error message should mention trafilatura"
    assert "crawl4ai" in error_text, "error message should mention crawl4ai"
    assert "readerlm" in error_text, "error message should mention readerlm"


async def test_execute_web_fetch_returns_service_unavailable_dict(redis):
    """execute_web_fetch must return {"error": "service_unavailable"} on FetchUnavailable."""
    from kycai.agents import tool_executor as _te

    async def _always_fetch_unavailable(url, **_kwargs):
        raise FetchUnavailable("all tiers failed (trafilatura, crawl4ai, readerlm)")

    with (
        patch.object(_te, "web_fetch", _always_fetch_unavailable),
        # is_safe_url is called inside web_fetch; we replaced web_fetch entirely,
        # so no need to patch it separately.
    ):
        result = await _te.execute_web_fetch(_FETCH_ARGS, user_id=_USER, redis=redis)

    assert result.get("error") == "service_unavailable", (
        f"expected service_unavailable, got: {result}"
    )


async def test_fetch_quota_not_charged_on_backend_unavailable(redis):
    """Quota must NOT be incremented when the fetch backend is unavailable."""
    from kycai.agents import tool_executor as _te

    inc_calls: list = []
    original_inc = _te.increment_tool_usage

    async def _track_inc(r, tid, tool, cost=1):
        inc_calls.append((tid, tool))
        return await original_inc(r, tid, tool, cost)

    async def _fetch_fail(url, **_kw):
        raise FetchUnavailable("trafilatura, crawl4ai, readerlm all failed")

    with (
        patch.object(_te, "web_fetch", _fetch_fail),
        patch.object(_te, "increment_tool_usage", side_effect=_track_inc),
    ):
        await _te.execute_web_fetch(_FETCH_ARGS, user_id=_USER, redis=redis)

    assert inc_calls == [], (
        f"increment_tool_usage should NOT fire on backend unavailable; got: {inc_calls}"
    )


# ── Part B: agent_loop dedup prevents infinite retry on same URL ──────────────


async def test_agent_loop_dedup_blocks_second_web_fetch_on_same_url(monkeypatch, redis):
    """The agent loop must return a duplicate_call result for the same URL on iter 2.

    Sequence:
      Iter 1 → tool_call web_fetch(url=X)  → executor returns content
      Iter 2 → tool_call web_fetch(url=X)  → dedup intercepts, returns duplicate_call
      Iter 3 → final content               → loop exits normally
    """
    import json

    _DUPE_URL = "https://example.com/article"

    responses = [
        # Iter 1: LLM calls web_fetch
        _FakeResp(_FakeMsg(
            content=None,
            tool_calls=[_FakeTool("t1", "web_fetch", f'{{"url": "{_DUPE_URL}"}}')],
        )),
        # Iter 2: LLM calls web_fetch AGAIN (same URL) — should be deduped
        _FakeResp(_FakeMsg(
            content=None,
            tool_calls=[_FakeTool("t2", "web_fetch", '{"url": "' + _DUPE_URL + '"}')],
        )),
        # Iter 3: final synthesis
        _FakeResp(_FakeMsg(content="Here is the summary.")),
    ]
    _patch_client(monkeypatch, responses)

    executor_calls: list[str] = []

    async def _counting_fetch(args, *, user_id, redis):
        executor_calls.append(args.get("url", ""))
        return {"url": args["url"], "content": "some fetched content"}

    monkeypatch.setitem(al.TOOL_EXECUTORS, "web_fetch", _counting_fetch)

    result = await handle_tooled_conversation(_USER, "summarize this page", redis=redis)

    assert "Here is the summary." in result
    # The executor should only be called ONCE despite two tool_call requests.
    assert executor_calls.count(_DUPE_URL) == 1, (
        f"executor called {executor_calls.count(_DUPE_URL)} times for same URL, expected 1"
    )


async def test_agent_loop_dedup_different_urls_both_executed(monkeypatch, redis):
    """Two different URLs in successive iterations must each reach the executor."""
    _URL_A = "https://example.com/a"
    _URL_B = "https://example.com/b"

    responses = [
        _FakeResp(_FakeMsg(
            content=None,
            tool_calls=[_FakeTool("t1", "web_fetch", f'{{"url": "{_URL_A}"}}')],
        )),
        _FakeResp(_FakeMsg(
            content=None,
            tool_calls=[_FakeTool("t2", "web_fetch", f'{{"url": "{_URL_B}"}}')],
        )),
        _FakeResp(_FakeMsg(content="Combined answer.")),
    ]
    _patch_client(monkeypatch, responses)

    called_urls: list[str] = []

    async def _fetch(args, *, user_id, redis):
        called_urls.append(args["url"])
        return {"url": args["url"], "content": "ok"}

    monkeypatch.setitem(al.TOOL_EXECUTORS, "web_fetch", _fetch)

    await handle_tooled_conversation(_USER, "compare pages", redis=redis)

    assert _URL_A in called_urls
    assert _URL_B in called_urls
