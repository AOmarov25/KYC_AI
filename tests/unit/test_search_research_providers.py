"""Unit tests for the research-deep-overhaul Phase A direct-API
search providers (Wikipedia, OpenAlex, Crossref) and the
``web_search_research`` aggregator.

We monkeypatch ``httpx.AsyncClient`` at the module level so no real
network traffic is made and we can assert exactly the request the
provider would send.
"""

from __future__ import annotations

from typing import Any

import pytest

from kycai.tools import search as S


# ── tiny fake httpx client ────────────────────────────────────────────────────


class _FakeResponse:
    def __init__(self, *, json_payload: Any = None, status_code: int = 200) -> None:
        self._payload = json_payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if not (200 <= self.status_code < 300):
            import httpx

            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code}",
                request=None,  # type: ignore[arg-type]
                response=None,  # type: ignore[arg-type]
            )

    def json(self) -> Any:
        return self._payload


class _FakeClient:
    def __init__(self, response_map: dict[str, _FakeResponse]) -> None:
        self._map = response_map
        self.last_url: str | None = None
        self.last_params: dict | None = None
        self.last_headers: dict | None = None

    async def __aenter__(self) -> "_FakeClient":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        return None

    async def get(self, url: str, *, params=None, headers=None) -> _FakeResponse:
        self.last_url = url
        self.last_params = params
        self.last_headers = headers
        for prefix, resp in self._map.items():
            if url.startswith(prefix):
                return resp
        return _FakeResponse(json_payload={}, status_code=404)


def _install_fake_client(
    monkeypatch: pytest.MonkeyPatch,
    response_map: dict[str, _FakeResponse],
) -> _FakeClient:
    fc = _FakeClient(response_map)

    def _factory(*args: Any, **kwargs: Any) -> _FakeClient:
        return fc

    monkeypatch.setattr(S.httpx, "AsyncClient", _factory)
    return fc


# ── Wikipedia ────────────────────────────────────────────────────────────────


def test_detect_lang_hint_cyrillic_to_ru() -> None:
    assert S._detect_lang_hint("Иммануил Кант Кёнигсберг") == "ru"
    assert S._detect_lang_hint("kant koenigsberg") == "en"
    assert S._detect_lang_hint("RTX 5090 vs MI350X") == "en"


@pytest.mark.asyncio
async def test_wikipedia_search_uses_lang_from_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fc = _install_fake_client(
        monkeypatch,
        {
            "https://ru.wikipedia.org/w/api.php": _FakeResponse(
                json_payload={
                    "query": {
                        "search": [
                            {
                                "title": "Иммануил Кант",
                                "snippet": '<span class="searchmatch">Кант</span> '
                                "был профессором",
                                "wordcount": 1234,
                            }
                        ]
                    }
                }
            )
        },
    )
    out = await S._wikipedia_search("Кант Кёнигсберг", max_results=5)
    assert len(out) == 1
    assert out[0].engine == "wikipedia"
    assert out[0].url.startswith("https://ru.wikipedia.org/wiki/")
    # Cyrillic title is %-encoded in the URL by quote(); decode for assertion
    from urllib.parse import unquote
    assert "Иммануил" in unquote(out[0].url)
    # snippet HTML stripped
    assert "<span" not in out[0].snippet
    assert "Кант" in out[0].snippet
    # used the ru endpoint
    assert "ru.wikipedia.org" in (fc.last_url or "")


@pytest.mark.asyncio
async def test_wikipedia_search_lang_hint_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fc = _install_fake_client(
        monkeypatch,
        {
            "https://en.wikipedia.org/w/api.php": _FakeResponse(
                json_payload={"query": {"search": [{"title": "X", "snippet": ""}]}}
            )
        },
    )
    out = await S._wikipedia_search("Кант", max_results=3, lang_hint="en")
    assert out and out[0].engine == "wikipedia"
    assert "en.wikipedia.org" in (fc.last_url or "")


@pytest.mark.asyncio
async def test_wikipedia_handles_http_error_gracefully(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_fake_client(
        monkeypatch,
        {
            "https://en.wikipedia.org/w/api.php": _FakeResponse(
                status_code=503, json_payload={}
            )
        },
    )
    out = await S._wikipedia_search("anything", max_results=3)
    assert out == []


# ── OpenAlex ─────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_openalex_search_reconstructs_abstract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fc = _install_fake_client(
        monkeypatch,
        {
            "https://api.openalex.org/works": _FakeResponse(
                json_payload={
                    "results": [
                        {
                            "id": "https://openalex.org/W123",
                            "doi": "https://doi.org/10.1234/abc",
                            "title": "Kant on lectures",
                            "publication_year": 1995,
                            "abstract_inverted_index": {
                                "Kant": [0],
                                "lectured": [1],
                                "extensively": [2],
                            },
                        }
                    ]
                }
            )
        },
    )
    out = await S._openalex_search("kant lectures", max_results=5)
    assert len(out) == 1
    r = out[0]
    assert r.engine == "openalex"
    assert r.url == "https://doi.org/10.1234/abc"  # DOI preferred
    assert "Kant lectured extensively" in r.snippet
    assert "(1995)" in r.snippet
    # polite mailto sent
    assert (fc.last_params or {}).get("mailto") == "kycai@kycai.net"


@pytest.mark.asyncio
async def test_openalex_falls_back_to_id_when_no_doi(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_fake_client(
        monkeypatch,
        {
            "https://api.openalex.org/works": _FakeResponse(
                json_payload={
                    "results": [
                        {
                            "id": "https://openalex.org/W777",
                            "title": "No-DOI paper",
                            "abstract_inverted_index": {},
                        }
                    ]
                }
            )
        },
    )
    out = await S._openalex_search("anything", max_results=5)
    assert len(out) == 1
    assert out[0].url == "https://openalex.org/W777"


# ── Crossref ─────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_crossref_search_strips_html_in_abstract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_fake_client(
        monkeypatch,
        {
            "https://api.crossref.org/works": _FakeResponse(
                json_payload={
                    "message": {
                        "items": [
                            {
                                "DOI": "10.5555/xyz",
                                "title": ["Critical analysis"],
                                "URL": "https://doi.org/10.5555/xyz",
                                "container-title": ["Kant Studies"],
                                "abstract": "<jats:p>An <i>important</i> work.</jats:p>",
                            }
                        ]
                    }
                }
            )
        },
    )
    out = await S._crossref_search("kant", max_results=5)
    assert len(out) == 1
    r = out[0]
    assert r.engine == "crossref"
    assert "[Kant Studies]" in r.snippet
    assert "<jats:p>" not in r.snippet
    assert "<i>" not in r.snippet
    assert "An important work." in r.snippet


@pytest.mark.asyncio
async def test_crossref_handles_missing_url_gracefully(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_fake_client(
        monkeypatch,
        {
            "https://api.crossref.org/works": _FakeResponse(
                json_payload={
                    "message": {
                        "items": [
                            {"DOI": "10.5555/x", "title": ["t"]},  # no URL field
                            {"title": ["no doi no url"]},  # nothing usable
                        ]
                    }
                }
            )
        },
    )
    out = await S._crossref_search("anything", max_results=5)
    assert len(out) == 1
    assert out[0].url == "https://doi.org/10.5555/x"


# ── web_search_research aggregator ───────────────────────────────────────────


@pytest.mark.asyncio
async def test_web_search_research_dedupes_and_merges(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Wikipedia + OpenAlex both return the same URL once → only one
    survives. SearXNG chain is disabled to keep the test isolated."""

    async def fake_wiki(query, *, max_results, lang_hint=None):
        return [
            S.SearchResult(
                title="Same",
                url="https://example.org/page",
                snippet="from wiki",
                engine="wikipedia",
            ),
            S.SearchResult(
                title="OnlyWiki",
                url="https://example.org/wiki-only",
                snippet="",
                engine="wikipedia",
            ),
        ]

    async def fake_oa(query, *, max_results):
        return [
            S.SearchResult(
                title="Same",
                url="https://example.org/page/",  # trailing slash, same after norm
                snippet="from oa",
                engine="openalex",
            ),
            S.SearchResult(
                title="OnlyOA",
                url="https://example.org/oa-only",
                snippet="",
                engine="openalex",
            ),
        ]

    async def fake_cr(query, *, max_results):
        return []

    async def fake_chain(query, *, max_results, freshness, categories):
        return []

    monkeypatch.setattr(S, "_wikipedia_search", fake_wiki)
    monkeypatch.setattr(S, "_openalex_search", fake_oa)
    monkeypatch.setattr(S, "_crossref_search", fake_cr)
    monkeypatch.setattr(S, "web_search", fake_chain)

    # Force settings to enable everything
    class _S:
        research_wikipedia_enabled = True
        research_openalex_enabled = True
        research_crossref_enabled = True
        research_searxng_enabled = False  # bypass chain for test isolation

    monkeypatch.setattr(S, "get_settings", lambda: _S())

    out = await S.web_search_research(
        "anything", max_results=10, anchor="anything"
    )
    urls = {r.url for r in out}
    assert "https://example.org/page" in urls or "https://example.org/page/" in urls
    assert "https://example.org/wiki-only" in urls
    assert "https://example.org/oa-only" in urls
    # dedupe: page + page/ collapse
    assert len([r for r in out if "page" in r.url and "only" not in r.url]) == 1


@pytest.mark.asyncio
async def test_web_search_research_isolates_provider_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If one provider raises, others still return results."""

    async def fake_wiki(query, *, max_results, lang_hint=None):
        raise RuntimeError("simulated wiki down")

    async def fake_oa(query, *, max_results):
        return [
            S.SearchResult(
                title="OA",
                url="https://x.test/oa",
                snippet="",
                engine="openalex",
            )
        ]

    async def fake_cr(query, *, max_results):
        return []

    monkeypatch.setattr(S, "_wikipedia_search", fake_wiki)
    monkeypatch.setattr(S, "_openalex_search", fake_oa)
    monkeypatch.setattr(S, "_crossref_search", fake_cr)

    class _S:
        research_wikipedia_enabled = True
        research_openalex_enabled = True
        research_crossref_enabled = True
        research_searxng_enabled = False

    monkeypatch.setattr(S, "get_settings", lambda: _S())

    out = await S.web_search_research("anything", max_results=10)
    assert len(out) == 1 and out[0].engine == "openalex"
