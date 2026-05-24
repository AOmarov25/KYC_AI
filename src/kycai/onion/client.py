"""HTTP client to the kyc-onion FastAPI shim.

The Telegram handler uses this client to fire requests at kyc-onion.
The shim bundles vendored OnionClaw + TorBot and routes through
kyc-tor:9050.

Endpoints (kyc-onion :8090):

  POST /investigate { "query": str, "max_engines": int = 6 }
       → { "results": [{"url", "title", "snippet", "engine"}, ...] }

  POST /dive { "url": str, "with_analysis": bool = true }
       → { "url", "title", "content", "size_bytes",
           "analysis": "...", "duration_s" }

  POST /map { "url": str, "depth": int = 2, "max_urls": int = 100 }
       → { "url", "tree": [...nested...], "stats": {...} }

  GET  /health
       → { "status": "ok"|"degraded", "tor_bootstrapped": bool, ... }

All POST endpoints are synchronous (the shim blocks until the
investigation finishes). Telegram handler runs them under a long
``async with anyio.move_on_after(...)`` so the user gets clean
"timed out, try again" errors instead of stuck conversations.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final

import httpx
import structlog

log = structlog.get_logger(__name__)


_DEFAULT_BASE_URL: Final[str] = "http://kyc-onion:8090"
_DEFAULT_TIMEOUT: Final[httpx.Timeout] = httpx.Timeout(
    connect=10.0,
    read=600.0,   # /dive can take up to 10 min for slow .onion sites
    write=10.0,
    pool=10.0,
)


class OnionKycError(Exception):
    """Generic /onionKyc pipeline failure."""


class OnionKycUnavailable(OnionKycError):
    """kyc-onion service is down or Tor isn't bootstrapped."""


class OnionKycTimeout(OnionKycError):
    """The investigation exceeded the configured timeout."""


@dataclass
class SearchHit:
    url: str
    title: str
    snippet: str
    engine: str


@dataclass
class DiveResult:
    url: str
    title: str
    content: str
    size_bytes: int
    analysis: str
    duration_s: float


@dataclass
class MapResult:
    url: str
    tree: dict[str, Any]
    stats: dict[str, Any]


class OnionKycClient:
    """Async HTTP client for the kyc-onion shim."""

    def __init__(
        self,
        base_url: str = _DEFAULT_BASE_URL,
        timeout: httpx.Timeout | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout or _DEFAULT_TIMEOUT

    async def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout,
                trust_env=False,
                follow_redirects=False,
            ) as client:
                resp = await client.post(f"{self._base_url}{path}", json=payload)
        except httpx.TimeoutException as exc:
            log.warning("onion_kyc.timeout", path=path, error=str(exc))
            raise OnionKycTimeout(str(exc)) from exc
        except httpx.HTTPError as exc:
            log.warning("onion_kyc.http_error", path=path, error=str(exc))
            raise OnionKycUnavailable(str(exc)) from exc

        if resp.status_code == 503:
            raise OnionKycUnavailable(
                "kyc-onion or Tor not ready (try again in 1-2 minutes)"
            )
        if resp.status_code != 200:
            raise OnionKycError(
                f"kyc-onion {path} returned HTTP {resp.status_code}: "
                f"{resp.text[:200]}"
            )
        return resp.json()

    async def investigate(
        self, query: str, *, max_engines: int = 6
    ) -> list[SearchHit]:
        """Search the dark web via OnionClaw's 12-engine aggregator."""
        data = await self._post(
            "/investigate", {"query": query, "max_engines": max_engines}
        )
        return [
            SearchHit(
                url=r["url"],
                title=r.get("title", ""),
                snippet=r.get("snippet", ""),
                engine=r.get("engine", "?"),
            )
            for r in (data.get("results") or [])
        ]

    async def dive(
        self, url: str, *, with_analysis: bool = True
    ) -> DiveResult:
        """Deep fetch + LLM analysis of a single .onion URL."""
        data = await self._post(
            "/dive", {"url": url, "with_analysis": with_analysis}
        )
        return DiveResult(
            url=data["url"],
            title=data.get("title", ""),
            content=data.get("content", ""),
            size_bytes=data.get("size_bytes", 0),
            analysis=data.get("analysis", ""),
            duration_s=data.get("duration_s", 0.0),
        )

    async def map(
        self, url: str, *, depth: int = 2, max_urls: int = 100
    ) -> MapResult:
        """TorBot breadth-first crawler — site link tree."""
        data = await self._post(
            "/map", {"url": url, "depth": depth, "max_urls": max_urls}
        )
        return MapResult(
            url=data["url"],
            tree=data.get("tree", {}),
            stats=data.get("stats", {}),
        )

    async def health(self) -> dict[str, Any]:
        """Liveness + readiness probe. Returns a JSON dict."""
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(connect=5.0, read=10.0, write=5.0, pool=5.0),
                trust_env=False,
            ) as client:
                resp = await client.get(f"{self._base_url}/health")
            return resp.json() if resp.status_code == 200 else {
                "status": "down",
                "http_status": resp.status_code,
            }
        except httpx.HTTPError as exc:
            return {"status": "down", "error": str(exc)}


__all__ = [
    "DiveResult",
    "MapResult",
    "OnionKycClient",
    "OnionKycError",
    "OnionKycTimeout",
    "OnionKycUnavailable",
    "SearchHit",
]
