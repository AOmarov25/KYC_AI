"""4-provider web_search + Jina web_fetch for Phase 5.3 tool use.

Public API
----------
``web_search(query, ...)``  — tries SearXNG → Brave → DDG → Tavily in the
order set by ``settings.search_provider_order``. First provider with >= 1
result wins; the rest are skipped. Raises :class:`SearchUnavailable` if
all four providers fail or return empty.

``web_fetch(url, ...)`` — fetches *url* via Jina Reader
(``https://r.jina.ai/<url>``), returning a markdown-flavoured digest of
the page. Runs through :func:`kycai.security.is_safe_url` first so
``file://`` / private-IP targets are rejected. Raises
:class:`FetchUnavailable` on network/HTTP errors. Content is truncated
AFTER the full fetch completes so we cut at a deterministic byte count
rather than relying on the upstream ``X-Max-Characters`` header.

Honest-bot User-Agent (2026-04-27)
----------------------------------
Outbound HTML fetches now identify themselves as ``KycAI`` with a
contact URL, replacing the prior ``Mozilla/5.0 ... Firefox/128.0``
browser-mimicking string. Site operators can log / whitelist / contact
us via the User-Agent — same pattern as Claude Code's ``Claude-User``
and OpenAI's ``ChatGPT-User``. Closes the single biggest gap with
industry honest-bot principles (Cloudflare, OWASP) without changing
behaviour or capability.

Observability
-------------
This module records **provider wins only** via
:func:`kycai.observability.metrics.inc_search_provider_win`. Tool-level
outcome (ok / blocked / quota / error) is the job of the outer executor
(Step 8) which wraps :func:`web_search` / :func:`web_fetch` with
:func:`kycai.security.audit.record_tool_call`.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import quote

import httpx
import structlog

from kycai.config.settings import get_settings
from kycai.observability.metrics import inc_fetch_backend_win, inc_search_provider_win
from kycai.security import is_safe_url

_JINA_URL_SAFE = ":/?#[]@!$&'()*+,;=%"

# Honest-bot User-Agent (2026-04-27 honesty-pass) — replaces a prior
# Mozilla/Firefox impersonation string. Site operators can identify,
# whitelist, or contact us via the User-Agent. Same pattern as Claude
# Code's "Claude-User (claude-cli/{ver}; +https://support.anthropic.com/)".
_HONEST_USER_AGENT: str = (
    "KycAI/1.0 (+https://kycai.net; ai-research-bot)"
)

# Wave 2 (2026-04-27) — honest UA pool for retry-on-403/429.
# All three identify as KycAI variants so a site operator can block
# ALL of them with a single ``User-agent: KycAI*`` line in
# robots.txt. The point is NOT to dodge bans — it's to give
# operators who don't realise our default UA is a research crawler
# a chance to react to the more specific *-Crawler / *-Reader names
# before deciding to block. If a site truly bans all three, we
# move to the next fetch tier instead of escalating UA further.
_UA_POOL: tuple[str, ...] = (
    _HONEST_USER_AGENT,
    "KycAI-Crawler/1.0 (+https://kycai.net; web-research-crawler)",
    "KycAI-Reader/1.0 (+https://kycai.net; content-reader)",
)

# Phase 5.4 — weather queries sometimes routed to Google Scholar by SearXNG's
# engine heuristics (e.g. "погода в Казани" returned 1552 Siege of Kazan
# academic papers in smoke test). Prepending !general !bing steers SearXNG to
# the general-search category and prefers Bing, which reliably returns the
# expected Yandex/Gismeteo/Meteoservice URLs.
_WEATHER_QUERY_RE = re.compile(
    r"\b(?:погода|weather|temperature|temp|прогноз\s+погоды|forecast)\b",
    re.IGNORECASE,
)


def _is_weather_query(q: str) -> bool:
    return bool(_WEATHER_QUERY_RE.search(q))


log = structlog.get_logger(__name__)

Freshness = Literal["any", "day", "week", "month", "year"]

# ── public dataclass ─────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class SearchResult:
    """Unified result shape across all four providers.

    ``engine`` is the SearXNG-style identifier. For non-SearXNG providers
    it's the provider name (``"brave"``, ``"ddg"``, ``"tavily"``). SearXNG
    leaves it as ``"searxng:<upstream>"`` (e.g. ``"searxng:google"``) so
    downstream analytics can see which meta-engine actually ran.
    ``score`` defaults to 0.0 for providers that don't rank.
    """

    title: str
    url: str
    snippet: str
    engine: str
    score: float = 0.0
    extra: dict[str, Any] = field(default_factory=dict)


# ── errors ───────────────────────────────────────────────────────────────────


class SearchUnavailable(RuntimeError):
    """All search providers failed or returned empty."""


class FetchUnavailable(RuntimeError):
    """Jina Reader fetch failed (network, HTTP error, or timeout)."""


# ── provider skeleton helpers ────────────────────────────────────────────────

_DEFAULT_TIMEOUT = httpx.Timeout(connect=5.0, read=15.0, write=5.0, pool=5.0)
_JINA_TIMEOUT = httpx.Timeout(connect=5.0, read=30.0, write=5.0, pool=5.0)

# Only log "BRAVE key missing → skipping" once per process so we don't
# spam the logs with every search.
_BRAVE_MISSING_LOGGED = False


def _freshness_to_searxng(f: Freshness) -> str | None:
    """SearXNG ``time_range`` mapping."""
    return {"day": "day", "week": "week", "month": "month", "year": "year"}.get(f)


def _freshness_to_brave(f: Freshness) -> str | None:
    """Brave ``freshness`` mapping (pd / pw / pm / py)."""
    return {"day": "pd", "week": "pw", "month": "pm", "year": "py"}.get(f)


def _freshness_to_tavily_days(f: Freshness) -> int | None:
    """Tavily ``days`` (applies only when topic='news')."""
    return {"day": 1, "week": 7, "month": 30, "year": 365}.get(f)


# ── provider implementations ─────────────────────────────────────────────────


async def _searxng_search(
    query: str, *, max_results: int, freshness: Freshness, categories: str
) -> list[SearchResult]:
    s = get_settings()
    base = s.searxng_base_url.rstrip("/")
    # Weather queries — prepend !general + engine hints to keep SearXNG away
    # from Google Scholar / archive routing. See _is_weather_query.
    effective_query = query
    effective_categories = categories
    if _is_weather_query(query):
        effective_query = f"!general !bing {query}"
        effective_categories = "general"
    data: dict[str, str] = {
        "q": effective_query,
        "format": "json",
        "categories": effective_categories,
        "safesearch": "0",
    }
    if tr := _freshness_to_searxng(freshness):
        data["time_range"] = tr
    try:
        async with httpx.AsyncClient(timeout=_DEFAULT_TIMEOUT, trust_env=False) as client:
            resp = await client.post(f"{base}/search", data=data)
            resp.raise_for_status()
            payload = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("search.searxng.failed", error=str(exc))
        return []

    out: list[SearchResult] = []
    for item in payload.get("results", [])[:max_results]:
        out.append(
            SearchResult(
                title=item.get("title", ""),
                url=item.get("url", ""),
                snippet=item.get("content", ""),
                engine=f"searxng:{item.get('engine', 'unknown')}",
                score=float(item.get("score") or 0.0),
            )
        )
    return out


async def _brave_search(
    query: str, *, max_results: int, freshness: Freshness
) -> list[SearchResult]:
    global _BRAVE_MISSING_LOGGED
    s = get_settings()
    if not s.brave_search_api_key:
        if not _BRAVE_MISSING_LOGGED:
            log.info("search.brave.key_missing_skipping_provider")
            _BRAVE_MISSING_LOGGED = True
        return []
    params: dict[str, str | int] = {"q": query, "count": max_results}
    if fr := _freshness_to_brave(freshness):
        params["freshness"] = fr
    headers = {
        "Accept": "application/json",
        "X-Subscription-Token": s.brave_search_api_key,
    }
    try:
        async with httpx.AsyncClient(timeout=_DEFAULT_TIMEOUT, trust_env=False) as client:
            resp = await client.get(
                "https://api.search.brave.com/res/v1/web/search",
                params=params,
                headers=headers,
            )
            resp.raise_for_status()
            payload = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("search.brave.failed", error=str(exc))
        return []

    items = ((payload.get("web") or {}).get("results") or [])[:max_results]
    return [
        SearchResult(
            title=item.get("title", ""),
            url=item.get("url", ""),
            snippet=item.get("description", ""),
            engine="brave",
        )
        for item in items
    ]


async def _ddg_search(query: str, *, max_results: int, freshness: Freshness) -> list[SearchResult]:
    timelimit = {"day": "d", "week": "w", "month": "m", "year": "y"}.get(freshness)

    def _sync() -> list[dict[str, Any]]:
        try:
            from ddgs import DDGS
        except ImportError as exc:
            raise RuntimeError("ddgs package not installed") from exc
        kwargs: dict[str, Any] = {"max_results": max_results}
        if timelimit is not None:
            kwargs["timelimit"] = timelimit
        with DDGS() as d:
            return list(d.text(query, **kwargs))

    try:
        items = await asyncio.get_running_loop().run_in_executor(None, _sync)
    except Exception as exc:
        log.warning("search.ddg.failed", error=str(exc))
        return []

    return [
        SearchResult(
            title=item.get("title", "") or "",
            url=item.get("href", "") or item.get("url", "") or "",
            snippet=item.get("body", "") or "",
            engine="ddg",
        )
        for item in items[:max_results]
    ]


async def _tavily_search(
    query: str, *, max_results: int, freshness: Freshness
) -> list[SearchResult]:
    s = get_settings()
    if not s.tavily_api_key:
        return []
    payload: dict[str, Any] = {
        "api_key": s.tavily_api_key,
        "query": query,
        "max_results": max_results,
    }
    if d := _freshness_to_tavily_days(freshness):
        payload["days"] = d
        payload["topic"] = "news"
    try:
        async with httpx.AsyncClient(timeout=_DEFAULT_TIMEOUT, trust_env=False) as client:
            resp = await client.post("https://api.tavily.com/search", json=payload)
            resp.raise_for_status()
            data = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("search.tavily.failed", error=str(exc))
        return []

    return [
        SearchResult(
            title=item.get("title", ""),
            url=item.get("url", ""),
            snippet=item.get("content", ""),
            engine="tavily",
            score=float(item.get("score") or 0.0),
        )
        for item in data.get("results", [])[:max_results]
    ]


# ── direct-API providers (research-deep-overhaul Phase A) ────────────────────
#
# When SearXNG's bottom-of-barrel engines flip to porn/SEO during cyrillic
# searches, the agent-loop ``web_search`` is fine — it's optimised for
# the chat lane's "look up one fact" pattern. /research is different:
# the orchestrator wants HIGH-QUALITY academic / encyclopedic sources by
# default, and only falls back to SEO when those come up empty.
#
# These three providers (Wikipedia opensearch, OpenAlex, Crossref) have
# no API key, no rate-limit problem at our volume, and answer the
# Cyrillic case (Wikipedia ru.wikipedia.org) properly. They are tried
# ALONGSIDE SearXNG (parallel fan-out) inside ``web_search_research``,
# not replacing it.


_RESEARCH_HTTP_TIMEOUT = httpx.Timeout(connect=5.0, read=10.0, write=5.0, pool=5.0)


def _detect_lang_hint(query: str) -> str:
    """Pick Wikipedia language by character class. Cyrillic → ``ru``,
    everything else → ``en``. Cheap; we don't need full lang-detect."""
    return "ru" if re.search(r"[А-Яа-яЁё]", query) else "en"


async def _wikipedia_search(
    query: str,
    *,
    max_results: int,
    lang_hint: str | None = None,
) -> list[SearchResult]:
    """Hit MediaWiki's ``list=search`` API directly.

    No auth, polite User-Agent, returns title + snippet. URL is
    derived from page title.
    """
    lang = lang_hint or _detect_lang_hint(query)
    base = f"https://{lang}.wikipedia.org/w/api.php"
    params = {
        "action": "query",
        "list": "search",
        "srsearch": query,
        "srlimit": str(max_results),
        "format": "json",
        "utf8": "1",
    }
    headers = {"User-Agent": _HONEST_USER_AGENT, "Accept": "application/json"}
    try:
        async with httpx.AsyncClient(
            timeout=_RESEARCH_HTTP_TIMEOUT, trust_env=False
        ) as client:
            resp = await client.get(base, params=params, headers=headers)
            resp.raise_for_status()
            payload = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        log.info("search.wikipedia.failed", error=str(exc))
        return []

    out: list[SearchResult] = []
    for item in payload.get("query", {}).get("search", []):
        title = item.get("title", "")
        if not title:
            continue
        url = (
            f"https://{lang}.wikipedia.org/wiki/"
            + quote(title.replace(" ", "_"), safe=":/")
        )
        snippet = re.sub(r"<[^>]+>", "", item.get("snippet", ""))
        out.append(
            SearchResult(
                title=title,
                url=url,
                snippet=snippet,
                engine="wikipedia",
                score=0.0,
                extra={"lang": lang, "wordcount": item.get("wordcount", 0)},
            )
        )
    return out


async def _openalex_search(
    query: str, *, max_results: int
) -> list[SearchResult]:
    """OpenAlex `/works` search — free academic index, no auth, 100k/day.

    Returns DOI landing pages where available; otherwise the OpenAlex
    work URL. Includes the abstract reconstruction (when present) as
    the snippet.
    """
    base = "https://api.openalex.org/works"
    # Polite mailto bumps us into the fast-pool — operators see us as
    # an identified bot rather than anonymous traffic.
    params = {
        "search": query,
        "per-page": str(min(max_results, 25)),
        "mailto": "kycai@kycai.net",
        "select": "id,doi,title,abstract_inverted_index,publication_year,authorships",
    }
    headers = {"User-Agent": _HONEST_USER_AGENT, "Accept": "application/json"}
    try:
        async with httpx.AsyncClient(
            timeout=_RESEARCH_HTTP_TIMEOUT, trust_env=False
        ) as client:
            resp = await client.get(base, params=params, headers=headers)
            resp.raise_for_status()
            payload = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        log.info("search.openalex.failed", error=str(exc))
        return []

    out: list[SearchResult] = []
    for item in payload.get("results", []):
        title = item.get("title") or ""
        if not title:
            continue
        doi = item.get("doi") or ""
        url = doi if doi.startswith("http") else (item.get("id") or "")
        if not url:
            continue
        snippet = _openalex_abstract(
            item.get("abstract_inverted_index") or {}
        )[:400]
        year = item.get("publication_year")
        if year:
            snippet = f"({year}) {snippet}"
        out.append(
            SearchResult(
                title=title,
                url=url,
                snippet=snippet,
                engine="openalex",
                score=0.0,
                extra={"doi": doi, "year": year},
            )
        )
    return out


def _openalex_abstract(inverted: dict[str, list[int]]) -> str:
    """OpenAlex returns abstracts as ``{word: [positions]}``. Reverse
    the inversion to a plain string. Empty dict → empty string."""
    if not inverted:
        return ""
    positions: list[tuple[int, str]] = []
    for word, idxs in inverted.items():
        for i in idxs:
            positions.append((i, word))
    positions.sort()
    return " ".join(w for _, w in positions)


async def _crossref_search(
    query: str, *, max_results: int
) -> list[SearchResult]:
    """Crossref `/works` search — free, no auth, polite mailto for fast-pool."""
    base = "https://api.crossref.org/works"
    params = {
        "query": query,
        "rows": str(min(max_results, 20)),
        "mailto": "kycai@kycai.net",
        "select": "DOI,title,abstract,issued,author,URL,container-title",
    }
    headers = {"User-Agent": _HONEST_USER_AGENT, "Accept": "application/json"}
    try:
        async with httpx.AsyncClient(
            timeout=_RESEARCH_HTTP_TIMEOUT, trust_env=False
        ) as client:
            resp = await client.get(base, params=params, headers=headers)
            resp.raise_for_status()
            payload = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        log.info("search.crossref.failed", error=str(exc))
        return []

    out: list[SearchResult] = []
    for item in payload.get("message", {}).get("items", []):
        titles = item.get("title") or []
        title = titles[0] if titles else ""
        if not title:
            continue
        url = item.get("URL") or ""
        if not url:
            doi = item.get("DOI")
            url = f"https://doi.org/{doi}" if doi else ""
        if not url:
            continue
        abstract = re.sub(r"<[^>]+>", "", item.get("abstract") or "")[:400]
        container = ""
        ct = item.get("container-title") or []
        if ct:
            container = f"[{ct[0]}] "
        snippet = (container + abstract).strip()
        out.append(
            SearchResult(
                title=title,
                url=url,
                snippet=snippet,
                engine="crossref",
                score=0.0,
                extra={"doi": item.get("DOI")},
            )
        )
    return out


async def web_search_research(
    query: str,
    *,
    max_results: int = 10,
    anchor: str | None = None,
    freshness: Freshness = "any",
    categories: str = "general",
) -> list[SearchResult]:
    """Research-grade search: parallel fan-out across direct academic
    APIs (Wikipedia, OpenAlex, Crossref) AND the existing SearXNG/Brave/
    DDG/Tavily chain, merged + deduped by URL.

    Direct providers are tried IN ADDITION TO, not instead of,
    ``web_search`` so the user gets:
      * Wikipedia / academic results when the topic matches them, and
      * SearXNG fallbacks for current-events / non-academic queries.

    The agent-loop ``web_search`` is unchanged. /research uses this
    function via ``collect_sources_for_plan`` and ``_execute_step_with_tools``.

    *anchor* is currently used only for logging — Phase B will use it
    to seed a relevance reranker.
    """
    s = get_settings()
    lang = _detect_lang_hint(query)

    coros: list[Any] = []
    labels: list[str] = []
    if s.research_wikipedia_enabled:
        coros.append(_wikipedia_search(query, max_results=max_results, lang_hint=lang))
        labels.append("wikipedia")
    if s.research_openalex_enabled:
        coros.append(_openalex_search(query, max_results=max_results))
        labels.append("openalex")
    if s.research_crossref_enabled:
        coros.append(_crossref_search(query, max_results=max_results))
        labels.append("crossref")
    # SearXNG / Brave / DDG / Tavily — funnel through ``web_search`` as
    # one logical "chain" provider so its first-win semantics still apply.
    if s.research_searxng_enabled:
        async def _chain() -> list[SearchResult]:
            try:
                return await web_search(
                    query,
                    max_results=max_results,
                    freshness=freshness,
                    categories=categories,
                )
            except SearchUnavailable:
                return []
        coros.append(_chain())
        labels.append("chain")

    results_per_provider = await asyncio.gather(*coros, return_exceptions=True)

    seen_urls: set[str] = set()
    merged: list[SearchResult] = []
    for label, payload in zip(labels, results_per_provider):
        if isinstance(payload, BaseException):
            log.info("research.provider.exc", provider=label, error=str(payload)[:200])
            continue
        for r in payload or []:
            key = r.url.rstrip("/").lower()
            if key in seen_urls:
                continue
            seen_urls.add(key)
            merged.append(r)

    log.info(
        "research.search.merged",
        anchor=(anchor or "")[:120],
        query=query[:120],
        total=len(merged),
        per_provider={
            label: 0 if isinstance(payload, BaseException) else len(payload or [])
            for label, payload in zip(labels, results_per_provider)
        },
    )
    return merged[:max_results]


# ── public API ───────────────────────────────────────────────────────────────


_PROVIDER_FUNCS = {
    "searxng": _searxng_search,
    "brave": _brave_search,
    "ddg": _ddg_search,
    "tavily": _tavily_search,
}


def _parse_provider_order(raw: str) -> list[str]:
    """Turn ``"searxng,brave,ddg,tavily"`` env value into a validated list."""
    out: list[str] = []
    for name in (n.strip() for n in raw.split(",")):
        if name in _PROVIDER_FUNCS and name not in out:
            out.append(name)
    return out or ["searxng", "brave", "ddg", "tavily"]


async def web_search(
    query: str,
    *,
    max_results: int = 5,
    freshness: Freshness = "any",
    categories: str = "general",
) -> list[SearchResult]:
    """Run *query* through the configured provider chain; return first win."""
    order = _parse_provider_order(get_settings().search_provider_order)

    for provider in order:
        fn = _PROVIDER_FUNCS[provider]
        # SearXNG takes `categories`; the other three don't.
        if provider == "searxng":
            results = await fn(
                query,
                max_results=max_results,
                freshness=freshness,
                categories=categories,
            )
        else:
            results = await fn(query, max_results=max_results, freshness=freshness)

        if results:
            inc_search_provider_win(provider)
            return results
    raise SearchUnavailable(f"all providers failed or empty for query={query!r}")


_MAX_REDIRECTS = 5


async def _safe_http_get(
    client: httpx.AsyncClient,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    max_redirects: int = _MAX_REDIRECTS,
    revalidate: bool = True,
) -> httpx.Response:
    """httpx GET with manual redirect follow + per-hop SSRF re-validation.

    ``follow_redirects=True`` lets an attacker bounce a safe URL into
    the internal network via a 302; httpx doesn't expose a per-hop hook
    strong enough to abort cleanly. This helper unrolls the redirect
    chain itself so we can pass every hop through :func:`is_safe_url`
    before issuing the next request.

    ``revalidate=False`` skips the gate for hosts we already trust
    (e.g., the Jina Reader base URL whose first hop is the API itself).
    """
    current = url
    for _ in range(max_redirects + 1):
        resp = await client.get(current, headers=headers or {})
        if resp.status_code not in (301, 302, 303, 307, 308):
            return resp
        location = resp.headers.get("location")
        if not location:
            return resp
        # Resolve relative Location headers against the previous URL.
        current = str(resp.url.join(location))
        if revalidate:
            await is_safe_url(current)
    raise httpx.TooManyRedirects(
        f"exceeded {max_redirects} redirects starting from {url}"
    )


async def _fetch_via_jina(url: str, *, timeout: float, proxy: str | None) -> str:
    """Emergency fallback to Jina Reader (Phase 7A kept behind a flag).

    After Phase 7A the cascade is trafilatura → crawl4ai → readerlm-v2.
    Jina remains reachable for operators who set JINA_API_KEY manually
    when the self-hosted stack is down, but it's off the default path.
    """
    s = get_settings()
    jina_base = s.jina_reader_base_url.rstrip("/")
    target = f"{jina_base}/{quote(url, safe=_JINA_URL_SAFE)}"
    headers: dict[str, str] = {"Accept": "text/plain"}
    if s.jina_api_key:
        headers["Authorization"] = f"Bearer {s.jina_api_key}"
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(connect=5.0, read=timeout, write=5.0, pool=5.0),
        trust_env=False,
        follow_redirects=False,
        proxy=proxy,
    ) as client:
        resp = await _safe_http_get(client, target, headers=headers)
        resp.raise_for_status()
        return resp.text


async def _fetch_via_trafilatura(url: str, *, timeout: float, proxy: str | None) -> str:
    """Phase 5.5 — keyless HTML→Markdown fallback when Jina fails.

    Trafilatura handles static HTML cleanly (news / wiki / forums).
    Does NOT render JS; for JS-heavy SPAs (crypto exchanges, weather
    widgets) this still gives skeleton markup — that's why weather_fetch
    exists as a dedicated tool.
    """
    try:
        import trafilatura
    except ImportError as exc:
        raise FetchUnavailable(f"trafilatura not installed: {exc}") from exc

    async with httpx.AsyncClient(
        timeout=httpx.Timeout(connect=5.0, read=timeout, write=5.0, pool=5.0),
        trust_env=False,
        follow_redirects=False,
        proxy=proxy,
    ) as client:
        # Wave 2 (2026-04-27) — UA-pool rotation on 403/429.
        # Each successive UA identifies as a different KycAI variant
        # so site operators who blocked our default name on a
        # whim get a chance to see the more-specific Crawler/Reader
        # names. After all three honest variants fail, we surface
        # the failure and the outer cascade moves to the next tier.
        last_resp: httpx.Response | None = None
        html = ""
        is_pdf = False
        for ua in _UA_POOL:
            resp = await _safe_http_get(
                client, url, headers={"User-Agent": ua}
            )
            last_resp = resp
            if resp.status_code in (403, 429):
                log.info(
                    "web_fetch.ua_rotation_retry",
                    url=url,
                    status=resp.status_code,
                    ua_index=_UA_POOL.index(ua),
                )
                continue
            resp.raise_for_status()
            ctype = (resp.headers.get("content-type") or "").lower()
            if ctype.startswith("application/pdf") or url.lower().endswith(".pdf"):
                # Wave 2 (2026-04-27) — PDF tier. Hand off to pypdf
                # via the dedicated extractor so the caller gets
                # markdown-flavoured text instead of binary garbage.
                from kycai.tools.pdf_extract import extract_pdf_text

                is_pdf = True
                pdf_bytes = resp.content
                text = extract_pdf_text(pdf_bytes)
                if text and len(text) >= 100:
                    return text
                raise FetchUnavailable(
                    f"pdf_extract: empty or too-short text for {url} "
                    f"({len(text or '')} chars from {len(pdf_bytes)} bytes)"
                )
            html = resp.text
            break
        else:
            # All UA variants got 403/429.
            status = last_resp.status_code if last_resp else "?"
            raise FetchUnavailable(
                f"trafilatura: blocked across all {len(_UA_POOL)} honest UAs "
                f"(last status {status}) for {url}"
            )

    if is_pdf:  # safety: should have returned above
        raise FetchUnavailable("pdf path didn't return")

    markdown = trafilatura.extract(
        html,
        output_format="markdown",
        include_comments=False,
        include_tables=True,
        favor_precision=True,
    )
    if not markdown or len(markdown) < 100:
        raise FetchUnavailable(
            f"trafilatura: empty or too-short extraction for {url} "
            f"(got {len(markdown or '')} chars)"
        )
    return markdown


async def web_fetch(
    url: str,
    *,
    max_chars: int = 100_000,
    timeout: float = 30.0,
    redis: Any = None,
) -> str:
    """Fetch *url* via the Phase 7A self-hosted cascade.

    Tier-1: Trafilatura — fast static-HTML extraction, no external deps.
    Tier-2: Crawl4AI — Playwright Chromium, handles JS-rendered SPAs.
    Tier-3: ReaderLM-v2 — raw HTML → LLM-cleaned Markdown, last resort.
    Emergency: Jina Reader — only if JINA_API_KEY is set AND the self-
    hosted stack failed at every tier. Kept off the default path so the
    bot can ship WITHOUT JINA_API_KEY per Phase 7A acceptance criteria.

    The ``redis`` parameter (2026-04-27) is optional but recommended:
    when present, robots.txt directives for the target host are
    cached for 1h to avoid hammering the file. Pass ``None`` to skip
    the robots.txt check entirely (e.g. test paths).

    Emits ``kycai_fetch_backend_wins_total{backend}`` with one of
    ``trafilatura | crawl4ai | readerlm | jina``. Raises
    :class:`FetchUnavailable` with a ``robots_disallowed`` reason
    when the host's robots.txt forbids our User-Agent.
    """
    # Local imports avoid a circular dependency at module import time.
    from kycai.tools.crawl4ai_client import Crawl4AIError, fetch_markdown
    from kycai.tools.rate_limit import RateLimited, acquire
    from kycai.tools.readerlm_client import ReaderLMError, html_to_markdown
    from kycai.tools.robots import BotDisallowed, ensure_allowed

    await is_safe_url(url)  # SSRF gate
    s = get_settings()
    proxy = s.telegram_proxy_url or None

    # 2026-04-27 — per-domain sliding-window rate-limit. Fires before
    # the robots check so a runaway loop hammering one host doesn't
    # also hammer that host's robots.txt. Fail-open on Redis error.
    try:
        await acquire(redis, url)
    except RateLimited as exc:
        raise FetchUnavailable(f"rate_limited: {exc}") from exc

    # Honest-bot robots.txt check (2026-04-27 honesty-pass). Fail-open
    # on network errors via ``ensure_allowed``'s internal try/except;
    # a robots-Disallow becomes a clean ``FetchUnavailable``.
    try:
        await ensure_allowed(url, redis=redis, proxy=proxy)
    except BotDisallowed as exc:
        raise FetchUnavailable(f"robots_disallowed: {exc}") from exc

    # Tier 0 (Wave 3, 2026-04-27) — API-first for sites that have
    # public no-auth APIs (Reddit, Wikipedia, GitHub issues, HN,
    # Lobsters). Cleaner data than HTML, never blocked, free.
    # Falls through silently if no handler matches the host.
    try:
        from kycai.tools.api_routers import APIRouterMiss, fetch_via_api

        body = await fetch_via_api(url, proxy=proxy)
        inc_fetch_backend_win("api")
        return body[:max_chars]
    except APIRouterMiss:
        pass  # no handler for this host → HTML cascade
    except Exception as exc:  # noqa: BLE001
        log.info("web_fetch.api.failed", url=url, error=str(exc))

    # Tier 1: Trafilatura
    try:
        body = await _fetch_via_trafilatura(url, timeout=timeout, proxy=proxy)
        inc_fetch_backend_win("trafilatura")
        return body[:max_chars]
    except (httpx.HTTPError, FetchUnavailable) as exc:
        log.info("web_fetch.trafilatura.miss", url=url, error=str(exc))

    # Tier 2: Crawl4AI
    try:
        body = await fetch_markdown(url, timeout=timeout)
        inc_fetch_backend_win("crawl4ai")
        return body[:max_chars]
    except Crawl4AIError as exc:
        log.info("web_fetch.crawl4ai.miss", url=url, error=str(exc))

    # Tier 3: ReaderLM-v2 — fetch raw HTML first, then post-process.
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(connect=5.0, read=timeout, write=5.0, pool=5.0),
            trust_env=False,
            follow_redirects=False,
            proxy=proxy,
        ) as client:
            raw = (
                await _safe_http_get(
                    client,
                    url,
                    headers={"User-Agent": _HONEST_USER_AGENT},
                )
            ).text
        body = await html_to_markdown(raw, timeout=timeout)
        inc_fetch_backend_win("readerlm")
        return body[:max_chars]
    except (httpx.HTTPError, ReaderLMError) as exc:
        log.warning("web_fetch.readerlm.failed", url=url, error=str(exc))

    # Tier 4 (Wave 2, 2026-04-27) — Wayback Machine fallback. The
    # Internet Archive routinely caches pages our direct tiers fail
    # on (Cloudflare blocks, 403s, dead links, geofences). This is
    # strictly read-only access to a public archive and respects the
    # archive's own throttling. We try BEFORE Jina because Jina is
    # paid + opt-in and Wayback is free + always available.
    try:
        from kycai.tools.wayback import WaybackUnavailable, fetch_via_wayback

        body = await fetch_via_wayback(url, timeout=timeout, proxy=proxy)
        inc_fetch_backend_win("wayback")
        return body[:max_chars]
    except WaybackUnavailable as exc:
        log.info("web_fetch.wayback.miss", url=url, error=str(exc))
    except Exception as exc:  # noqa: BLE001
        log.warning("web_fetch.wayback.failed", url=url, error=str(exc))

    # Emergency: Jina Reader only if JINA_API_KEY is explicitly set.
    if s.jina_api_key:
        try:
            body = await _fetch_via_jina(url, timeout=timeout, proxy=proxy)
            inc_fetch_backend_win("jina")
            return body[:max_chars]
        except httpx.HTTPError as exc:
            log.warning("web_fetch.jina.emergency_failed", url=url, error=str(exc))

    raise FetchUnavailable(
        f"all tiers failed (trafilatura, crawl4ai, readerlm, wayback"
        f"{', jina' if s.jina_api_key else ''}) for {url}"
    )


# structlog eats the `logging` import otherwise; keep it as a hook for
# tests that reach for ``logging.getLogger(__name__)``.
logging.getLogger(__name__).addHandler(logging.NullHandler())
