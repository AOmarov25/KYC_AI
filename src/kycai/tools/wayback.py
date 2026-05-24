"""Wayback Machine fallback tier (Wave 2, 2026-04-27).

When all four direct-fetch tiers (Trafilatura, Crawl4AI, ReaderLM,
Jina) fail — typically because the live site blocks our bot UA,
geofences us, or has gone temporarily offline — we ask the Internet
Archive for a recent cached snapshot. This is a strictly read-only
fetch from a public archive, with no impact on the live host.

Why bother
----------

* Real coverage win on news/blog/docs sites that serve a 200 to
  Googlebot but a 403 to ours — Wayback has Googlebot's snapshot.
* Recovers from temporary outages: a 503 on the live site rarely
  affects archive.org.
* Time-machine: lets the LLM cite a stable point-in-time URL even
  when the live page changes.

API used
--------

  GET https://archive.org/wayback/available?url=<encoded>

Returns JSON ``{"url": ..., "archived_snapshots": {"closest": {...}}}``
with the snapshot URL we then fetch via Trafilatura's plain HTTP
path (no further cascade — if even Wayback's HTML fails to extract,
the fetch is genuinely unrecoverable).

Failure mode
------------

Fail-clean: any error (no snapshot, archive.org timeout, snapshot
itself returns non-2xx, extracted text too short) raises
``FetchUnavailable`` so the outer cascade can move to its next
fallback (Jina). We never crash the bot on archive lookup failure.
"""

from __future__ import annotations

import asyncio
from typing import Any, Final
from urllib.parse import quote

import httpx
import structlog

log = structlog.get_logger(__name__)


_AVAILABILITY_URL: Final[str] = "https://archive.org/wayback/available"
_TIMEOUT: Final[httpx.Timeout] = httpx.Timeout(
    connect=5.0, read=20.0, write=5.0, pool=5.0
)


class WaybackUnavailable(Exception):
    """Wayback didn't have a usable snapshot for the URL."""


async def fetch_via_wayback(
    url: str,
    *,
    timeout: float = 20.0,
    proxy: str | None = None,
) -> str:
    """Look up a Wayback snapshot for *url* and return its markdown text.

    Caller's responsibility: pass an URL that already failed direct
    fetch — there's no point asking the archive for a live URL.
    """
    from kycai.tools.search import _HONEST_USER_AGENT  # avoid cycle

    # 1. Ask Wayback whether a snapshot exists.
    avail_url = f"{_AVAILABILITY_URL}?url={quote(url, safe=':/?#&=%')}"
    try:
        async with httpx.AsyncClient(
            timeout=_TIMEOUT,
            trust_env=False,
            follow_redirects=True,
            proxy=proxy,
        ) as client:
            resp = await client.get(
                avail_url, headers={"User-Agent": _HONEST_USER_AGENT}
            )
        resp.raise_for_status()
        data = resp.json()
    except (httpx.HTTPError, ValueError, asyncio.TimeoutError) as exc:
        log.info("wayback.availability_failed", url=url, error=str(exc))
        raise WaybackUnavailable(f"availability lookup failed: {exc}") from exc

    snap = (data.get("archived_snapshots") or {}).get("closest") or {}
    snap_url = snap.get("url")
    if not snap_url or not snap.get("available"):
        log.info("wayback.no_snapshot", url=url)
        raise WaybackUnavailable(f"no snapshot for {url}")

    # 2. Wayback URLs that include ``id_`` strip injected archive
    # navigation chrome. Without it the snapshot has the toolbar
    # banner that pollutes Trafilatura's extraction.
    if "/web/" in snap_url and "id_/" not in snap_url:
        snap_url = snap_url.replace("/web/", "/web/", 1).replace(
            snap_url.split("/web/")[1].split("/")[0],
            snap_url.split("/web/")[1].split("/")[0] + "id_",
            1,
        )

    log.info("wayback.snapshot_found", original=url, snapshot=snap_url[:200])

    # 3. Fetch the snapshot via the same Trafilatura path. Note: we
    # call the inner helper directly, NOT ``web_fetch``, to avoid
    # infinite recursion (web_fetch falls back into us).
    from kycai.tools.search import _fetch_via_trafilatura

    try:
        body = await _fetch_via_trafilatura(
            snap_url, timeout=timeout, proxy=proxy
        )
    except Exception as exc:  # noqa: BLE001
        log.info("wayback.snapshot_fetch_failed", snapshot=snap_url, error=str(exc))
        raise WaybackUnavailable(f"snapshot fetch failed: {exc}") from exc

    if not body or len(body) < 100:
        raise WaybackUnavailable(
            f"snapshot text too short ({len(body or '')} chars)"
        )
    return body


__all__ = ["WaybackUnavailable", "fetch_via_wayback"]
