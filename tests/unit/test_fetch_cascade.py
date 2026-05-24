"""Integration tests for the Phase 7A fetch cascade order (7/8).

Exercises the Trafilatura → Crawl4AI → ReaderLM-v2 → (emergency Jina)
fallback ordering defined in kycai.tools.search.web_fetch. Each test
stubs the exact subset of tiers needed to verify the winner tier is
selected and higher tiers are NOT called (no wasted quota).
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from kycai.tools.search import FetchUnavailable, web_fetch


def _patch_ssrf_allow(monkeypatch: pytest.MonkeyPatch) -> None:
    from kycai.security import guardrails as g

    async def fake_resolve(_host: str) -> list[str]:
        return ["93.184.216.34"]

    monkeypatch.setattr(g, "_resolve_host", fake_resolve)


def _stub_settings(monkeypatch: pytest.MonkeyPatch, *, jina_key: str = "") -> None:
    """Provide a deterministic Settings instance without touching .env."""
    from kycai.tools import search as s_mod

    class _S:
        crawl4ai_url = "http://c4ai-fake:11235"
        readerlm_url = "http://rlm-fake:8083"
        jina_reader_base_url = "https://r.jina.ai"
        jina_api_key = jina_key
        telegram_proxy_url = ""

    monkeypatch.setattr(s_mod, "get_settings", lambda: _S())


async def test_trafilatura_wins_downstream_tiers_not_called(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tier 1 success → Crawl4AI and ReaderLM must NOT be called."""
    _patch_ssrf_allow(monkeypatch)
    _stub_settings(monkeypatch)

    from kycai.tools import search as s_mod

    async def trafilatura_ok(*_args, **_kwargs):
        return "# From Trafilatura\n\nArticle body"

    crawl4ai_spy = AsyncMock(return_value="should-not-be-called")
    readerlm_spy = AsyncMock(return_value="should-not-be-called")

    monkeypatch.setattr(s_mod, "_fetch_via_trafilatura", trafilatura_ok)
    monkeypatch.setattr("kycai.tools.crawl4ai_client.fetch_markdown", crawl4ai_spy)
    monkeypatch.setattr("kycai.tools.readerlm_client.html_to_markdown", readerlm_spy)

    out = await web_fetch("https://example.com/a")
    assert out.startswith("# From Trafilatura")
    crawl4ai_spy.assert_not_awaited()
    readerlm_spy.assert_not_awaited()


async def test_crawl4ai_wins_when_trafilatura_misses(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tier 1 miss → Tier 2 wins → Tier 3 must NOT be called."""
    _patch_ssrf_allow(monkeypatch)
    _stub_settings(monkeypatch)

    from kycai.tools import search as s_mod

    async def trafilatura_miss(*_args, **_kwargs):
        raise FetchUnavailable("empty")

    async def crawl4ai_ok(url, *, timeout=30.0):  # noqa: ARG001
        return "# From Crawl4AI\n\nRendered SPA content"

    readerlm_spy = AsyncMock(return_value="should-not-be-called")

    monkeypatch.setattr(s_mod, "_fetch_via_trafilatura", trafilatura_miss)
    monkeypatch.setattr("kycai.tools.crawl4ai_client.fetch_markdown", crawl4ai_ok)
    monkeypatch.setattr("kycai.tools.readerlm_client.html_to_markdown", readerlm_spy)

    out = await web_fetch("https://spa.example.com/app")
    assert out.startswith("# From Crawl4AI")
    readerlm_spy.assert_not_awaited()


async def test_readerlm_wins_when_trafilatura_and_crawl4ai_miss(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tiers 1 and 2 miss → Tier 3 (ReaderLM on raw HTML) wins."""
    _patch_ssrf_allow(monkeypatch)
    _stub_settings(monkeypatch)

    from kycai.tools import crawl4ai_client as c4ai_mod
    from kycai.tools import search as s_mod

    async def trafilatura_miss(*_args, **_kwargs):
        raise FetchUnavailable("empty")

    async def crawl4ai_miss(url, *, timeout=30.0):  # noqa: ARG001
        raise c4ai_mod.Crawl4AIError("empty markdown")

    async def readerlm_ok(html, **_kwargs):  # noqa: ARG001
        return "# From ReaderLM\n\nLLM-cleaned markdown"

    monkeypatch.setattr(s_mod, "_fetch_via_trafilatura", trafilatura_miss)
    monkeypatch.setattr("kycai.tools.crawl4ai_client.fetch_markdown", crawl4ai_miss)
    monkeypatch.setattr("kycai.tools.readerlm_client.html_to_markdown", readerlm_ok)

    # ReaderLM needs raw HTML; stub the inline httpx.AsyncClient used in
    # web_fetch's Tier-3 branch to return HTML without network access.
    class _StubClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def get(self, *_args, **_kwargs):
            resp = MagicMock()
            resp.text = "<html><body><p>raw</p></body></html>"
            return resp

    monkeypatch.setattr("kycai.tools.search.httpx.AsyncClient", lambda **_: _StubClient())

    out = await web_fetch("https://hard.example.com/x")
    assert out.startswith("# From ReaderLM")


async def test_all_self_hosted_miss_without_jina_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every self-hosted tier fails and no JINA_API_KEY → FetchUnavailable."""
    _patch_ssrf_allow(monkeypatch)
    _stub_settings(monkeypatch, jina_key="")

    from kycai.tools import crawl4ai_client as c4ai_mod
    from kycai.tools import readerlm_client as rlm_mod
    from kycai.tools import search as s_mod

    async def trafilatura_miss(*_args, **_kwargs):
        raise FetchUnavailable("empty")

    async def crawl4ai_miss(*_args, **_kwargs):
        raise c4ai_mod.Crawl4AIError("502")

    async def readerlm_miss(*_args, **_kwargs):
        raise rlm_mod.ReaderLMError("timeout")

    monkeypatch.setattr(s_mod, "_fetch_via_trafilatura", trafilatura_miss)
    monkeypatch.setattr("kycai.tools.crawl4ai_client.fetch_markdown", crawl4ai_miss)
    monkeypatch.setattr("kycai.tools.readerlm_client.html_to_markdown", readerlm_miss)

    class _StubClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def get(self, *_args, **_kwargs):
            resp = MagicMock()
            resp.text = "<html/>"
            return resp

    monkeypatch.setattr("kycai.tools.search.httpx.AsyncClient", lambda **_: _StubClient())

    with pytest.raises(FetchUnavailable, match="all tiers failed"):
        await web_fetch("https://example.com/none")


async def test_jina_emergency_reached_when_api_key_set_and_self_hosted_miss(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When all self-hosted tiers fail AND JINA_API_KEY is set, emergency
    Jina tier must be tried."""
    _patch_ssrf_allow(monkeypatch)
    _stub_settings(monkeypatch, jina_key="sk-jina-emergency")

    from kycai.tools import crawl4ai_client as c4ai_mod
    from kycai.tools import readerlm_client as rlm_mod
    from kycai.tools import search as s_mod

    async def trafilatura_miss(*_args, **_kwargs):
        raise FetchUnavailable("empty")

    async def crawl4ai_miss(*_args, **_kwargs):
        raise c4ai_mod.Crawl4AIError("empty")

    async def readerlm_miss(*_args, **_kwargs):
        raise rlm_mod.ReaderLMError("timeout")

    async def jina_ok(*_args, **_kwargs):
        return "# From Jina Emergency"

    monkeypatch.setattr(s_mod, "_fetch_via_trafilatura", trafilatura_miss)
    monkeypatch.setattr("kycai.tools.crawl4ai_client.fetch_markdown", crawl4ai_miss)
    monkeypatch.setattr("kycai.tools.readerlm_client.html_to_markdown", readerlm_miss)
    monkeypatch.setattr(s_mod, "_fetch_via_jina", jina_ok)

    class _StubClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def get(self, *_args, **_kwargs):
            resp = MagicMock()
            resp.text = "<html/>"
            return resp

    monkeypatch.setattr("kycai.tools.search.httpx.AsyncClient", lambda **_: _StubClient())

    out = await web_fetch("https://example.com/emergency")
    assert out.startswith("# From Jina Emergency")
