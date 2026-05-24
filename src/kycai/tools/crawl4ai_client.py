"""Crawl4AI client wrapper (Phase 7A 3/8).

Fetches clean Markdown from an arbitrary URL via the self-hosted
Crawl4AI service (``POST /md``). Replaces Jina Reader as the Tier-2
fallback in the fetch cascade:

    Trafilatura (fast, static HTML)
        ↓ empty / too short
    Crawl4AI   (Playwright Chromium, JS-rendered sites)   ← this module
        ↓ empty / too short
    ReaderLM-v2 (raw-HTML → MD LLM, last resort)

Only runs against the internal 10.200.0.2:11235 endpoint — the service
is not exposed publicly. Two-attempt retry with exponential backoff
(1 s, 2 s); anything longer blocks the agent loop for too long.
"""

from __future__ import annotations

import asyncio
import json
import time

import httpx
import structlog

from kycai.config.settings import get_settings
from kycai.observability.metrics import (
    inc_crawl4ai_failure,
    observe_crawl4ai_latency,
)

log = structlog.get_logger(__name__)

_DEFAULT_TIMEOUT = httpx.Timeout(connect=5.0, read=30.0, write=5.0, pool=5.0)
_MAX_ATTEMPTS = 2
_BASE_BACKOFF = 1.0  # seconds


class Crawl4AIError(Exception):
    """Unrecoverable Crawl4AI failure (after retries or explicit error)."""


async def fetch_markdown(
    url: str,
    *,
    timeout: float = 30.0,
) -> str:
    """Fetch *url* via Crawl4AI and return its Markdown body.

    Raises :class:`Crawl4AIError` on non-2xx responses, empty markdown,
    network timeouts, or connection failures after ``_MAX_ATTEMPTS`` tries.
    Caller is expected to catch and fall through to the next cascade tier.

    Returns
    -------
    str
        The ``markdown`` field from the ``POST /md`` response body. Guaranteed
        non-empty on success.
    """
    s = get_settings()
    base = s.crawl4ai_url.rstrip("/")
    endpoint = f"{base}/md"

    t = httpx.Timeout(
        connect=5.0,
        read=min(timeout, _DEFAULT_TIMEOUT.read or 30.0),
        write=5.0,
        pool=5.0,
    )

    last_error = "no_attempt"
    for attempt in range(_MAX_ATTEMPTS):
        start = time.monotonic()
        try:
            async with httpx.AsyncClient(timeout=t, trust_env=False) as client:
                resp = await client.post(endpoint, json={"url": url})
            elapsed = time.monotonic() - start
            observe_crawl4ai_latency(elapsed)

            if resp.status_code != 200:
                last_error = f"http_{resp.status_code}"
                log.warning(
                    "crawl4ai.non_2xx",
                    url=url,
                    status=resp.status_code,
                    attempt=attempt + 1,
                    elapsed_s=round(elapsed, 3),
                )
            else:
                try:
                    body = resp.json()
                except (json.JSONDecodeError, ValueError) as exc:
                    last_error = f"json_decode: {exc}"
                    log.warning("crawl4ai.bad_json", url=url, attempt=attempt + 1)
                else:
                    md = body.get("markdown") or ""
                    if not isinstance(md, str):
                        # Some Crawl4AI versions return {"markdown": {"raw_markdown": ...}}.
                        md = md.get("raw_markdown", "") if isinstance(md, dict) else ""
                    if md.strip():
                        log.info(
                            "crawl4ai.ok",
                            url=url,
                            chars=len(md),
                            attempt=attempt + 1,
                            elapsed_s=round(elapsed, 3),
                        )
                        return md
                    last_error = "empty_markdown"
                    log.warning("crawl4ai.empty", url=url, attempt=attempt + 1)

        except httpx.HTTPError as exc:
            elapsed = time.monotonic() - start
            observe_crawl4ai_latency(elapsed)
            last_error = f"{type(exc).__name__}: {exc}"
            log.warning(
                "crawl4ai.http_error",
                url=url,
                attempt=attempt + 1,
                error=str(exc),
                elapsed_s=round(elapsed, 3),
            )

        if attempt < _MAX_ATTEMPTS - 1:
            await asyncio.sleep(_BASE_BACKOFF * (2**attempt))

    inc_crawl4ai_failure(
        reason="empty_markdown" if last_error == "empty_markdown" else "http_error"
    )
    raise Crawl4AIError(
        f"crawl4ai failed for {url} after {_MAX_ATTEMPTS} attempts: {last_error}"
    )
