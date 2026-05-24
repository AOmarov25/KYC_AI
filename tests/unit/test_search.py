"""Unit tests for kycai.tools.search — offline via httpx.MockTransport.

Provider chain uses ``settings.search_provider_order`` = "searxng,brave,ddg,tavily".
Each test monkeypatches the specific provider functions or stubs httpx
to verify chain ordering, empty-result fallback, error fallback, and the
client-side slicing / freshness mapping.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from kycai.tools import search as s_mod
from kycai.tools.search import (
    FetchUnavailable,
    SearchResult,
    SearchUnavailable,
    _parse_provider_order,
    web_fetch,
    web_search,
)


class _Settings:
    """Minimal stand-in for Settings; only fields search.py reads."""

    def __init__(
        self,
        *,
        searxng_base_url: str = "http://kyc-searxng:8080",
        brave_search_api_key: str = "",
        tavily_api_key: str = "",
        jina_reader_base_url: str = "https://r.jina.ai",
        jina_api_key: str = "",
        search_provider_order: str = "searxng,brave,ddg,tavily",
        telegram_proxy_url: str = "",
    ) -> None:
        self.searxng_base_url = searxng_base_url
        self.brave_search_api_key = brave_search_api_key
        self.tavily_api_key = tavily_api_key
        self.jina_reader_base_url = jina_reader_base_url
        self.jina_api_key = jina_api_key
        self.search_provider_order = search_provider_order
        self.telegram_proxy_url = telegram_proxy_url


@pytest.fixture(autouse=True)
def _reset_brave_log_flag():
    """The one-shot Brave-key-missing log flag must not leak between tests."""
    s_mod._BRAVE_MISSING_LOGGED = False
    yield
    s_mod._BRAVE_MISSING_LOGGED = False


# ── transport helpers ────────────────────────────────────────────────────────


def _mock_transport(routes: dict[str, dict[str, Any]]) -> httpx.MockTransport:
    """Return a MockTransport that matches on (method, URL-prefix)."""

    def handler(request: httpx.Request) -> httpx.Response:
        key = f"{request.method} {request.url}"
        for prefix, spec in routes.items():
            if key.startswith(prefix):
                return httpx.Response(
                    spec.get("status", 200),
                    json=spec.get("json"),
                    text=spec.get("text"),
                    headers=spec.get("headers", {}),
                )
        return httpx.Response(599, text=f"no route for {key}")

    return httpx.MockTransport(handler)


def _patch_httpx_client(monkeypatch, transport: httpx.MockTransport) -> None:
    """Make every AsyncClient() call share one MockTransport."""
    orig = httpx.AsyncClient.__init__

    def new_init(self, *args, **kwargs):
        kwargs["transport"] = transport
        kwargs.pop("trust_env", None)
        orig(self, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", new_init)


# ── 1. searxng primary success ───────────────────────────────────────────────


async def test_searxng_primary_success(monkeypatch):
    settings = _Settings()
    monkeypatch.setattr(s_mod, "get_settings", lambda: settings)
    transport = _mock_transport(
        {
            "POST http://kyc-searxng:8080/search": {
                "json": {
                    "results": [
                        {
                            "title": f"Result {i}",
                            "url": f"https://ex.com/{i}",
                            "content": "snippet",
                            "engine": "google",
                            "score": 1.0 - i * 0.1,
                        }
                        for i in range(5)
                    ]
                }
            }
        }
    )
    _patch_httpx_client(monkeypatch, transport)

    results = await web_search("anthropic", max_results=5)
    assert len(results) == 5
    assert all(isinstance(r, SearchResult) for r in results)
    assert results[0].engine == "searxng:google"
    assert results[0].score == 1.0


# ── 2. searxng empty → brave fallback ────────────────────────────────────────


async def test_searxng_empty_triggers_fallback(monkeypatch):
    settings = _Settings(brave_search_api_key="brave-key")
    monkeypatch.setattr(s_mod, "get_settings", lambda: settings)
    transport = _mock_transport(
        {
            "POST http://kyc-searxng:8080/search": {"json": {"results": []}},
            "GET https://api.search.brave.com/res/v1/web/search": {
                "json": {
                    "web": {
                        "results": [{"title": "B1", "url": "https://b.com/1", "description": "d"}]
                    }
                }
            },
        }
    )
    _patch_httpx_client(monkeypatch, transport)

    results = await web_search("anthropic", max_results=5)
    assert len(results) == 1
    assert results[0].engine == "brave"


# ── 3. searxng HTTP error → brave fallback ───────────────────────────────────


async def test_searxng_exception_triggers_fallback(monkeypatch):
    settings = _Settings(brave_search_api_key="brave-key")
    monkeypatch.setattr(s_mod, "get_settings", lambda: settings)
    transport = _mock_transport(
        {
            "POST http://kyc-searxng:8080/search": {"status": 502, "text": "Bad Gateway"},
            "GET https://api.search.brave.com/res/v1/web/search": {
                "json": {
                    "web": {"results": [{"title": "B", "url": "https://b/", "description": ""}]}
                }
            },
        }
    )
    _patch_httpx_client(monkeypatch, transport)
    results = await web_search("q")
    assert len(results) == 1
    assert results[0].engine == "brave"


# ── 4. brave skipped when no key (and logs once) ─────────────────────────────


async def test_brave_secondary_when_no_key_skipped(monkeypatch, caplog):
    # No brave key, no tavily key → force DDG to take over.
    settings = _Settings()
    monkeypatch.setattr(s_mod, "get_settings", lambda: settings)

    # SearXNG empty, Brave skipped (no key), DDG returns one.
    transport = _mock_transport(
        {
            "POST http://kyc-searxng:8080/search": {"json": {"results": []}},
        }
    )
    _patch_httpx_client(monkeypatch, transport)

    async def fake_ddg(query, *, max_results, freshness):
        return [SearchResult(title="D", url="https://d/", snippet="", engine="ddg")]

    monkeypatch.setattr(s_mod, "_ddg_search", fake_ddg)
    monkeypatch.setitem(s_mod._PROVIDER_FUNCS, "ddg", fake_ddg)

    results = await web_search("q")
    assert results[0].engine == "ddg"
    # One-time log flag flipped.
    assert s_mod._BRAVE_MISSING_LOGGED is True


# ── 5. brave secondary success ───────────────────────────────────────────────


async def test_brave_secondary_success(monkeypatch):
    settings = _Settings(brave_search_api_key="BR-KEY")
    monkeypatch.setattr(s_mod, "get_settings", lambda: settings)
    captured_headers: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "kyc-searxng":
            return httpx.Response(200, json={"results": []})
        if request.url.host == "api.search.brave.com":
            captured_headers.update(dict(request.headers))
            return httpx.Response(
                200,
                json={
                    "web": {"results": [{"title": "B", "url": "https://b/", "description": "x"}]}
                },
            )
        return httpx.Response(599)

    _patch_httpx_client(monkeypatch, httpx.MockTransport(handler))
    results = await web_search("q")
    assert results[0].engine == "brave"
    assert captured_headers.get("x-subscription-token") == "BR-KEY"


# ── 6. DDG tertiary ──────────────────────────────────────────────────────────


async def test_ddg_tertiary_fallback(monkeypatch):
    settings = _Settings()  # no brave, no tavily keys
    monkeypatch.setattr(s_mod, "get_settings", lambda: settings)
    transport = _mock_transport({"POST http://kyc-searxng:8080/search": {"json": {"results": []}}})
    _patch_httpx_client(monkeypatch, transport)

    async def fake_ddg(query, *, max_results, freshness):
        return [SearchResult(title="DDG", url="https://ddg/", snippet="", engine="ddg")]

    monkeypatch.setitem(s_mod._PROVIDER_FUNCS, "ddg", fake_ddg)
    results = await web_search("q")
    assert results[0].engine == "ddg"


# ── 7. tavily last resort ────────────────────────────────────────────────────


async def test_tavily_quaternary_last_resort(monkeypatch):
    settings = _Settings(tavily_api_key="tvly-1")
    monkeypatch.setattr(s_mod, "get_settings", lambda: settings)
    transport = _mock_transport(
        {
            "POST http://kyc-searxng:8080/search": {"json": {"results": []}},
            "POST https://api.tavily.com/search": {
                "json": {
                    "results": [{"title": "T", "url": "https://t/", "content": "cc", "score": 0.8}]
                }
            },
        }
    )
    _patch_httpx_client(monkeypatch, transport)

    async def fake_ddg_empty(query, *, max_results, freshness):
        return []

    monkeypatch.setitem(s_mod._PROVIDER_FUNCS, "ddg", fake_ddg_empty)
    results = await web_search("q")
    assert results[0].engine == "tavily"
    assert results[0].score == 0.8


# ── 8. all 4 fail → SearchUnavailable ────────────────────────────────────────


async def test_all_providers_fail_raises(monkeypatch):
    settings = _Settings()
    monkeypatch.setattr(s_mod, "get_settings", lambda: settings)
    transport = _mock_transport({"POST http://kyc-searxng:8080/search": {"json": {"results": []}}})
    _patch_httpx_client(monkeypatch, transport)

    async def fake_empty(*a, **kw):
        return []

    monkeypatch.setitem(s_mod._PROVIDER_FUNCS, "ddg", fake_empty)
    # brave + tavily skip by empty keys.

    with pytest.raises(SearchUnavailable):
        await web_search("q")


# ── 9. max_results sliced client-side ────────────────────────────────────────


async def test_max_results_sliced_client_side(monkeypatch):
    settings = _Settings()
    monkeypatch.setattr(s_mod, "get_settings", lambda: settings)
    transport = _mock_transport(
        {
            "POST http://kyc-searxng:8080/search": {
                "json": {
                    "results": [
                        {
                            "title": f"T{i}",
                            "url": f"https://x/{i}",
                            "content": "",
                            "engine": "google",
                        }
                        for i in range(20)  # SearXNG returned 20
                    ]
                }
            }
        }
    )
    _patch_httpx_client(monkeypatch, transport)

    results = await web_search("q", max_results=3)
    assert len(results) == 3


# ── 10. freshness maps to time_range ─────────────────────────────────────────


async def test_freshness_maps_to_time_range(monkeypatch):
    settings = _Settings()
    monkeypatch.setattr(s_mod, "get_settings", lambda: settings)
    captured_body: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        # Body is form-encoded — parse manually.
        body = request.content.decode()
        for kv in body.split("&"):
            if "=" in kv:
                k, v = kv.split("=", 1)
                captured_body[k] = v
        return httpx.Response(200, json={"results": []})

    _patch_httpx_client(monkeypatch, httpx.MockTransport(handler))

    # No results → will fall through, but we just want to capture the request.
    async def fake_empty(*a, **kw):
        return []

    monkeypatch.setitem(s_mod._PROVIDER_FUNCS, "ddg", fake_empty)
    with pytest.raises(SearchUnavailable):
        await web_search("q", freshness="week")

    assert captured_body.get("time_range") == "week"


# ── 11. web_fetch w/ Jina API key → Bearer header ────────────────────────────


async def test_web_fetch_jina_with_key(monkeypatch):
    settings = _Settings(jina_api_key="jina-k")
    monkeypatch.setattr(s_mod, "get_settings", lambda: settings)
    captured: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(dict(request.headers))
        return httpx.Response(200, text="# Title\n\nbody")

    _patch_httpx_client(monkeypatch, httpx.MockTransport(handler))

    # SSRF bypass — stub _resolve_host to a public IP.
    from kycai.security import guardrails as g

    async def fake_resolve(_host):
        return ["93.184.216.34"]

    monkeypatch.setattr(g, "_resolve_host", fake_resolve)

    out = await web_fetch("https://example.com/page")
    assert out.startswith("# Title")
    assert captured.get("authorization") == "Bearer jina-k"


# ── 12. web_fetch w/o Jina key → no Authorization header ─────────────────────


async def test_web_fetch_without_jina_key_exhausts_self_hosted_cascade(monkeypatch):
    """Phase 7A: without JINA_API_KEY, web_fetch must not reach the Jina
    emergency tier. When all self-hosted tiers (trafilatura → crawl4ai →
    readerlm) fail on too-thin content, we raise FetchUnavailable."""
    settings = _Settings()
    monkeypatch.setattr(s_mod, "get_settings", lambda: settings)

    def handler(request: httpx.Request) -> httpx.Response:
        # Trafilatura gets non-article text, crawl4ai and readerlm get
        # non-JSON responses — every tier must miss.
        return httpx.Response(200, text="body only")

    _patch_httpx_client(monkeypatch, httpx.MockTransport(handler))

    from kycai.security import guardrails as g

    async def fake_resolve(_host):
        return ["93.184.216.34"]

    monkeypatch.setattr(g, "_resolve_host", fake_resolve)

    with pytest.raises(FetchUnavailable, match="all tiers failed"):
        await web_fetch("https://example.com/page")


# ── 13. web_fetch truncated at max_chars ─────────────────────────────────────


async def test_web_fetch_truncated_at_max_chars(monkeypatch):
    """Phase 7A: trafilatura tier-1 returns a large markdown, which the
    cascade must truncate at max_chars before returning."""
    settings = _Settings()
    monkeypatch.setattr(s_mod, "get_settings", lambda: settings)

    # Build big HTML with real article structure so trafilatura will
    # extract it instead of rejecting as empty/tiny.
    paragraph = "<p>" + "word " * 500 + "</p>"
    big_html = (
        "<html><body><article><h1>Very Long Document</h1>"
        + paragraph * 100
        + "</article></body></html>"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=big_html)

    _patch_httpx_client(monkeypatch, httpx.MockTransport(handler))

    from kycai.security import guardrails as g

    async def fake_resolve(_host):
        return ["93.184.216.34"]

    monkeypatch.setattr(g, "_resolve_host", fake_resolve)

    out = await web_fetch("https://example.com/big", max_chars=5_000)
    # Trafilatura-extracted markdown is the first success in the cascade.
    # Exact length depends on extraction output, but must respect the cap.
    assert len(out) <= 5_000
    assert len(out) > 100  # sanity: trafilatura produced meaningful output


# ── 14. fetch HTTP error raises FetchUnavailable ─────────────────────────────


async def test_web_fetch_http_error_raises(monkeypatch):
    settings = _Settings()
    monkeypatch.setattr(s_mod, "get_settings", lambda: settings)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="upstream down")

    _patch_httpx_client(monkeypatch, httpx.MockTransport(handler))

    from kycai.security import guardrails as g

    async def fake_resolve(_host):
        return ["93.184.216.34"]

    monkeypatch.setattr(g, "_resolve_host", fake_resolve)

    with pytest.raises(FetchUnavailable):
        await web_fetch("https://example.com/x")


# ── Phase 5.5 — Trafilatura fallback path ────────────────────────────────────


async def test_web_fetch_jina_451_falls_back_to_trafilatura(monkeypatch):
    """Jina returns 451; Trafilatura extracts markdown from direct HTML."""
    settings = _Settings()
    monkeypatch.setattr(s_mod, "get_settings", lambda: settings)

    # Real-ish HTML with enough content for trafilatura to extract.
    big_html = (
        "<html><body><article><h1>Test Article</h1>"
        + "<p>This is a meaningful article with real content. " * 20
        + "</p></article></body></html>"
    )

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "r.jina.ai":
            return httpx.Response(451, text="Unavailable For Legal Reasons")
        # Direct GET to example.com from trafilatura path.
        return httpx.Response(200, text=big_html)

    _patch_httpx_client(monkeypatch, httpx.MockTransport(handler))

    from kycai.security import guardrails as g

    async def fake_resolve(_host):
        return ["93.184.216.34"]

    monkeypatch.setattr(g, "_resolve_host", fake_resolve)

    out = await web_fetch("https://example.com/article")
    assert "Test Article" in out or "meaningful article" in out


async def test_web_fetch_both_backends_fail_raises(monkeypatch):
    settings = _Settings()
    monkeypatch.setattr(s_mod, "get_settings", lambda: settings)

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="bad gateway")

    _patch_httpx_client(monkeypatch, httpx.MockTransport(handler))

    from kycai.security import guardrails as g

    async def fake_resolve(_host):
        return ["93.184.216.34"]

    monkeypatch.setattr(g, "_resolve_host", fake_resolve)

    with pytest.raises(FetchUnavailable, match="all tiers failed"):
        await web_fetch("https://example.com/x")


# ── provider-order parsing (helper exercised by many tests) ──────────────────


def test_parse_provider_order_validates_names():
    assert _parse_provider_order("searxng,brave,ddg,tavily") == [
        "searxng",
        "brave",
        "ddg",
        "tavily",
    ]
    assert _parse_provider_order("brave, bogus, ddg") == ["brave", "ddg"]
    assert _parse_provider_order("") == ["searxng", "brave", "ddg", "tavily"]
    # Duplicates deduped, order preserved.
    assert _parse_provider_order("ddg,ddg,searxng") == ["ddg", "searxng"]
