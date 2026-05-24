"""FastAPI shim for kyc-onion.

(Phase 27, 2026-04-27)

Calls vendored OnionClaw's ``sicry`` library directly — it exposes
clean ``search``, ``fetch``, ``ask``, ``crawl`` functions. The CLI
scripts in OnionClaw (search.py / fetch.py / ask.py / pipeline.py)
are NOT imported because they ``argparse.parse_args()`` at module
load time and crash on import.

TorBot remains vendored at ``/opt/torbot`` as a backup map engine
when ``sicry.crawl`` fails for whatever reason — the operator-facing
``/onionKyc_map`` command auto-selects whichever works.

Endpoints
---------

  POST /investigate {"query": str, "max_engines": int = 6}
       → sicry.search across 12+ .onion / clearnet engines
       Response: {"results": [{"url", "title", "snippet", "engine"}]}

  POST /dive {"url": str, "with_analysis": bool = true}
       → sicry.fetch + sicry.ask (LLM analysis via litellm-proxy)
       Response: {"url", "title", "content", "size_bytes",
                  "analysis", "duration_s"}

  POST /map {"url": str, "depth": int = 2, "max_urls": int = 100}
       → sicry.crawl (breadth-first link tree)
       Response: {"url", "tree": {...}, "stats": {...}}

  GET /health
       → liveness + Tor bootstrap status

All sync sicry calls run inside ``asyncio.to_thread`` so the FastAPI
event loop stays responsive while a long /dive blocks. Errors are
returned as JSON with the right HTTP status (503 = Tor not ready,
500 = sicry internal error).
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
from typing import Any

import structlog
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field


log = structlog.get_logger(__name__)


app = FastAPI(
    title="kyc-onion",
    description="OnionClaw + TorBot HTTP shim for /onionKyc pipeline",
    version="1.0",
)


# ── Vendored library imports (sicry only — CLI scripts skipped) ──────────


def _import_sicry():
    """Lazy import — defers ImportError to per-endpoint 500 instead of
    crashing the shim at startup. /health still works either way."""
    if "/opt/onionclaw" not in sys.path:
        sys.path.insert(0, "/opt/onionclaw")
    import sicry  # type: ignore[import-untyped]
    return sicry


# ── Body models ───────────────────────────────────────────────────────────


class InvestigateBody(BaseModel):
    query: str = Field(..., min_length=2, max_length=500)
    max_engines: int = Field(6, ge=1, le=12)


class DiveBody(BaseModel):
    url: str = Field(..., min_length=8)
    with_analysis: bool = True


class MapBody(BaseModel):
    url: str = Field(..., min_length=8)
    depth: int = Field(2, ge=1, le=4)
    max_urls: int = Field(100, ge=1, le=500)


# ── Tor bootstrap probe ───────────────────────────────────────────────────


def _tor_socks_url(scheme: str = "socks5h") -> str:
    """Build the Tor SOCKS URL.

    ``socks5h`` (default) — proxy-side DNS, mandatory for .onion lookups.
    ``socks5``  — local DNS; httpx + socksio only understands this.
    """
    return (
        f"{scheme}://{os.environ.get('TOR_SOCKS_HOST', 'kyc-tor')}:"
        f"{os.environ.get('TOR_SOCKS_PORT', '9050')}"
    )


async def _check_tor_bootstrapped() -> tuple[bool, str]:
    """Probe Tor liveness via plain TCP to kyc-tor:9050.

    A full bootstrap-progress check via Tor's ControlPort would need
    a shared cookie file (kyc-tor has it locked down to its own user)
    or a hashed password — both add brittleness for little gain.

    Instead: if the SOCKS port accepts TCP connections, treat Tor as
    "reachable" and let sicry's own per-fetch timeouts (60-90s in
    OnionClaw defaults) discover whether circuits are actually built.
    /investigate / /dive will surface the failure cleanly with a
    structured 500 if Tor's circuits aren't ready yet.

    Returns ``(True, "tor_socks_reachable")`` if TCP succeeds.
    """
    import socket

    host = os.environ.get("TOR_SOCKS_HOST", "kyc-tor")
    port = int(os.environ.get("TOR_SOCKS_PORT", "9050"))

    def _tcp_check() -> bool:
        try:
            with socket.create_connection((host, port), timeout=1.5):
                return True
        except Exception:  # noqa: BLE001
            return False

    tcp_ok = await asyncio.to_thread(_tcp_check)
    if not tcp_ok:
        return False, "tor_socks_unreachable"
    return True, "tor_socks_reachable"


# ── /investigate ──────────────────────────────────────────────────────────


def _do_search(query: str, max_engines: int) -> list[dict[str, Any]]:
    sicry = _import_sicry()
    # max_engines passed as max_workers since sicry parallelises across
    # engines via worker count; for our 6-12 typical range that's
    # also a reasonable cap on result diversity.
    raw = sicry.search(
        query=query, max_results=20, max_workers=max_engines
    )
    out: list[dict[str, Any]] = []
    for r in raw or []:
        if not isinstance(r, dict):
            continue
        out.append({
            "url": str(r.get("url", "")),
            "title": str(r.get("title", "")),
            "snippet": str(r.get("snippet", r.get("description", "")))[:500],
            "engine": str(r.get("engine", r.get("source", "?"))),
        })
    return out


@app.post("/investigate")
async def investigate(body: InvestigateBody):
    ok, detail = await _check_tor_bootstrapped()
    if not ok:
        raise HTTPException(503, f"tor_not_ready: {detail}")
    log.info("onion.investigate", query=body.query[:80], engines=body.max_engines)
    try:
        results = await asyncio.to_thread(
            _do_search, body.query, body.max_engines
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("onion.investigate.failed", error=str(exc))
        raise HTTPException(500, f"search failed: {exc}") from exc
    return {"results": results}


# ── /dive ─────────────────────────────────────────────────────────────────


def _do_dive(url: str, with_analysis: bool) -> dict[str, Any]:
    sicry = _import_sicry()
    start = time.monotonic()

    fetched = sicry.fetch(url=url)
    if not isinstance(fetched, dict):
        fetched = {}

    title = str(fetched.get("title", ""))[:200]
    body_text = str(
        fetched.get("text") or fetched.get("content") or fetched.get("body", "")
    )

    analysis = ""
    if with_analysis and body_text:
        try:
            analysis = sicry.ask(
                content=body_text[:8000],
                query="",
                mode="threat_intel",
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("onion.dive.analysis_failed", error=str(exc))
            analysis = f"(analysis unavailable: {exc})"

    duration = time.monotonic() - start
    return {
        "url": url,
        "title": title,
        "content": body_text[:30_000],
        "size_bytes": len(body_text.encode("utf-8")),
        "analysis": str(analysis)[:8000],
        "duration_s": round(duration, 2),
    }


@app.post("/dive")
async def dive(body: DiveBody):
    ok, detail = await _check_tor_bootstrapped()
    if not ok:
        raise HTTPException(503, f"tor_not_ready: {detail}")
    log.info("onion.dive", url=body.url[:120], analysis=body.with_analysis)
    try:
        return await asyncio.to_thread(_do_dive, body.url, body.with_analysis)
    except Exception as exc:  # noqa: BLE001
        log.warning("onion.dive.failed", error=str(exc))
        raise HTTPException(500, f"dive failed: {exc}") from exc


# ── /map ──────────────────────────────────────────────────────────────────


def _do_map(url: str, depth: int, max_urls: int) -> dict[str, Any]:
    """Primary: sicry.crawl (it's a breadth-first crawler with tree
    output). TorBot stays vendored as a manual backup the operator
    can swap in if sicry's crawler regresses."""
    sicry = _import_sicry()
    start = time.monotonic()

    result = sicry.crawl(
        seed_url=url,
        max_depth=depth,
        max_pages=max_urls,
        stay_on_domain=True,
        extract_entities=False,
    )

    duration = time.monotonic() - start

    # ``CrawlResult`` is a dataclass; convert to dict best-effort.
    if hasattr(result, "__dict__"):
        result_dict = {k: v for k, v in vars(result).items() if not k.startswith("_")}
    elif isinstance(result, dict):
        result_dict = dict(result)
    else:
        result_dict = {"raw": str(result)}

    # Build a simple tree summary from the crawl pages list
    pages = result_dict.get("pages") or result_dict.get("results") or []
    tree: dict[str, list[str]] = {}
    if isinstance(pages, list):
        for p in pages[:max_urls]:
            if isinstance(p, dict):
                u = p.get("url", "")
                parent = p.get("parent_url") or p.get("parent") or "ROOT"
                tree.setdefault(parent, []).append(u)
            elif isinstance(p, str):
                tree.setdefault("ROOT", []).append(p)

    stats = {
        "duration_s": round(duration, 2),
        "depth": depth,
        "max_urls": max_urls,
        "pages_crawled": len(pages) if isinstance(pages, list) else 0,
    }

    return {"url": url, "tree": tree, "stats": stats}


@app.post("/map")
async def map_endpoint(body: MapBody):
    ok, detail = await _check_tor_bootstrapped()
    if not ok:
        raise HTTPException(503, f"tor_not_ready: {detail}")
    log.info("onion.map", url=body.url[:120], depth=body.depth)
    try:
        return await asyncio.to_thread(
            _do_map, body.url, body.depth, body.max_urls
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("onion.map.failed", error=str(exc))
        raise HTTPException(500, f"map failed: {exc}") from exc


# ── /health ───────────────────────────────────────────────────────────────


@app.get("/health")
async def health():
    ok, detail = await _check_tor_bootstrapped()
    sicry_ok = True
    try:
        _import_sicry()
    except Exception as exc:  # noqa: BLE001
        sicry_ok = False
        log.warning("onion.health.sicry_import_failed", error=str(exc))
    return JSONResponse(
        {
            "status": "ok" if ok and sicry_ok else "degraded",
            "tor_bootstrapped": ok,
            "tor_detail": detail,
            "sicry_loaded": sicry_ok,
        },
        status_code=200 if ok else 503,
    )
