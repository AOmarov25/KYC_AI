"""ReaderLM-v2 client wrapper (Phase 7A 4/8).

Last-resort Tier-3 fallback in the fetch cascade. When Trafilatura
and Crawl4AI both fail to extract clean content from a URL, the raw
HTML is sent to the self-hosted ReaderLM-v2 llama.cpp endpoint
(deployed in commit 2) which emits clean Markdown.

Per Jina's model card:
  - No system prompt / prefix required; plain HTML goes in the user
    message, clean Markdown comes out.
  - Temperature 0 for deterministic extraction.
  - 29 languages including Russian.

Calls hit ``POST /v1/chat/completions`` directly on the llama.cpp
server (port 8083). Routing via LiteLLM is NOT required — ReaderLM
is a pure transformation service, not part of the user-facing LLM
stack, so we skip LiteLLM's per-user metering layer.
"""

from __future__ import annotations

import json
import time

import httpx
import structlog

from kycai.config.settings import get_settings
from kycai.observability.metrics import (
    inc_readerlm_failure,
    observe_readerlm_latency,
)

log = structlog.get_logger(__name__)

_DEFAULT_TIMEOUT = httpx.Timeout(connect=5.0, read=60.0, write=10.0, pool=5.0)
_MODEL_ALIAS = "readerlm"


class ReaderLMError(Exception):
    """Unrecoverable ReaderLM-v2 failure."""


async def html_to_markdown(
    html: str,
    *,
    max_tokens: int = 32_768,
    timeout: float = 60.0,
) -> str:
    """Convert raw *html* into clean Markdown via ReaderLM-v2.

    Parameters
    ----------
    html:
        Raw HTML document body. Do NOT pre-process or summarize —
        ReaderLM-v2 was trained on full HTML.
    max_tokens:
        Upper bound on output length. Default 32K covers typical
        article-sized pages. The llama.cpp container is sized for
        131K total context; bigger inputs need a larger service.
    timeout:
        Per-call read timeout in seconds.

    Returns
    -------
    str
        Markdown body. Guaranteed non-empty on success.

    Raises
    ------
    ReaderLMError
        On non-2xx response, empty content, or network failure.
    """
    s = get_settings()
    base = s.readerlm_url.rstrip("/")
    endpoint = f"{base}/v1/chat/completions"

    payload = {
        "model": _MODEL_ALIAS,
        "messages": [{"role": "user", "content": html}],
        "max_tokens": max_tokens,
        "temperature": 0.0,
        "top_p": 1.0,
    }

    t = httpx.Timeout(
        connect=_DEFAULT_TIMEOUT.connect,
        read=timeout,
        write=_DEFAULT_TIMEOUT.write,
        pool=_DEFAULT_TIMEOUT.pool,
    )

    start = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=t, trust_env=False) as client:
            resp = await client.post(endpoint, json=payload)
    except httpx.HTTPError as exc:
        elapsed = time.monotonic() - start
        observe_readerlm_latency(elapsed)
        inc_readerlm_failure(reason=type(exc).__name__)
        log.warning(
            "readerlm.http_error",
            error=str(exc),
            html_chars=len(html),
            elapsed_s=round(elapsed, 3),
        )
        raise ReaderLMError(f"readerlm http error: {exc}") from exc

    elapsed = time.monotonic() - start
    observe_readerlm_latency(elapsed)

    if resp.status_code != 200:
        inc_readerlm_failure(reason=f"http_{resp.status_code}")
        log.warning(
            "readerlm.non_2xx",
            status=resp.status_code,
            html_chars=len(html),
            elapsed_s=round(elapsed, 3),
        )
        raise ReaderLMError(f"readerlm non-2xx: {resp.status_code}")

    try:
        body = resp.json()
    except (json.JSONDecodeError, ValueError) as exc:
        inc_readerlm_failure(reason="bad_json")
        log.warning("readerlm.bad_json", error=str(exc))
        raise ReaderLMError(f"readerlm bad json: {exc}") from exc
    choices = body.get("choices") or []
    content = ""
    if choices:
        content = ((choices[0].get("message") or {}).get("content") or "").strip()
    if not content:
        inc_readerlm_failure(reason="empty_content")
        log.warning("readerlm.empty", html_chars=len(html), elapsed_s=round(elapsed, 3))
        raise ReaderLMError("readerlm returned empty content")

    log.info(
        "readerlm.ok",
        html_chars=len(html),
        markdown_chars=len(content),
        elapsed_s=round(elapsed, 3),
    )
    return content
