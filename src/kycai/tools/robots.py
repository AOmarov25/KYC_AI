"""robots.txt compliance for outbound web fetches (2026-04-27 honesty pass).

Cloudflare's "honest bot" principles + OpenAI's ChatGPT-User pattern
both require that crawlers fetch ``robots.txt`` before fetching a
target page and obey ``Disallow:`` directives matching their
User-Agent. The leaked Claude Code source mentions robots.txt only
in a comment ("site operators match in robots.txt") without an
actual parser. This module fills that gap for our stack.

Behaviour
---------
* On first fetch to a host: GET ``<scheme>://<host>/robots.txt`` with
  the same honest User-Agent the main fetch will use.
* Cache the parsed rules in Redis under ``robots:<host>`` with
  ``_TTL_SECONDS = 3600`` (1 hour). Most operators only rotate
  robots.txt during deploys; an hour is short enough to pick up
  intentional blocks quickly without hammering the file.
* On cache miss: fetch + parse via ``urllib.robotparser``. On any
  network / parse failure → fail-OPEN (allow the request) and log
  a warning. We never want a flaky robots.txt server to break the
  user's web_fetch.
* Match against the bot's User-Agent (``KycAI``) AND the wildcard
  ``*`` rules. Either disallow → block.

Public API
----------
* ``is_allowed(url) -> bool`` — async; cache-aware. Returns True
  when robots.txt either allows our UA OR couldn't be parsed.
* ``BotDisallowed`` — raised by ``ensure_allowed`` for cleaner
  call-site control.

Wiring
------
``web_fetch`` calls ``ensure_allowed`` between the SSRF gate and
the first tier-1 fetch attempt. A robots-disallow becomes a
structured ``FetchUnavailable("robots_disallowed")`` so the agent
loop can route the failure honestly to the user (vs pretending
the page didn't exist).
"""

from __future__ import annotations

import asyncio
from typing import Any, Final
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import httpx
import structlog

log = structlog.get_logger(__name__)


# Match the ``KycAI/1.0 ...`` family. We pass the full UA string
# from the caller; ``RobotFileParser.can_fetch`` does prefix-match
# semantics so passing ``KycAI`` matches ``KycAI/1.0``.
_BOT_NAME: Final[str] = "KycAI"

# Per-host TTL. Operators rarely change robots.txt; an hour is the
# happy middle between staleness and hammering.
_TTL_SECONDS: Final[int] = 3600

# Hard cap on robots.txt body — RFC 9309 §2.5 recommends ≥500 KB
# but real-world robots.txt files exceed 5 MB on big sites
# (e.g. amazon.com). Cap at 1 MB to bound memory.
_MAX_ROBOTS_BYTES: Final[int] = 1_000_000

# Network deadlines tight: a slow robots.txt must NOT bottleneck
# the overall fetch.
_FETCH_TIMEOUT: Final[float] = 5.0


class BotDisallowed(Exception):
    """Raised when robots.txt explicitly disallows our UA from *url*."""

    def __init__(self, url: str, host: str) -> None:
        self.url = url
        self.host = host
        super().__init__(
            f"robots.txt at {host} disallows {_BOT_NAME} from fetching {url}"
        )


def _redis_key(host: str) -> str:
    return f"robots:{host.lower()}"


async def _fetch_robots_txt(
    host: str,
    scheme: str,
    proxy: str | None,
) -> str | None:
    """GET ``{scheme}://{host}/robots.txt`` with the honest UA.

    Returns the body text on success, ``None`` on any failure
    (404 / timeout / TLS error / oversized). Failures are
    fail-open; ``is_allowed`` interprets ``None`` as "no robots.txt
    found, treat as fully open".
    """
    from kycai.tools.search import _HONEST_USER_AGENT  # avoid cycle

    url = f"{scheme}://{host}/robots.txt"
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(connect=2.0, read=_FETCH_TIMEOUT,
                                  write=2.0, pool=2.0),
            trust_env=False,
            follow_redirects=True,  # robots.txt redirects are fine
            proxy=proxy,
        ) as client:
            resp = await client.get(
                url, headers={"User-Agent": _HONEST_USER_AGENT}
            )
    except (httpx.HTTPError, OSError) as exc:
        log.info("robots.fetch_failed", host=host, error=str(exc))
        return None

    if resp.status_code == 404:
        return ""  # explicit "no rules" → empty body, allow everything
    if resp.status_code != 200:
        log.info("robots.non_2xx", host=host, status=resp.status_code)
        return None
    body = resp.text
    if len(body.encode("utf-8")) > _MAX_ROBOTS_BYTES:
        log.warning("robots.oversized", host=host, bytes=len(body))
        return None
    return body


def _parse(body: str, base_url: str) -> RobotFileParser:
    parser = RobotFileParser()
    parser.set_url(base_url)
    parser.parse(body.splitlines())
    return parser


async def is_allowed(url: str, *, redis: Any = None, proxy: str | None = None) -> bool:
    """Check whether *url* may be fetched per its host's robots.txt.

    Fail-open: any failure to fetch / parse robots.txt returns True.
    Caller's responsibility to log the network error separately.
    """
    try:
        parsed = urlparse(url)
    except Exception:
        return True

    host = (parsed.hostname or "").lower()
    scheme = (parsed.scheme or "https").lower()
    if not host or scheme not in ("http", "https"):
        return True

    # 1. Cache lookup
    cached_body: str | None = None
    if redis is not None:
        try:
            raw = await redis.get(_redis_key(host))
            if raw is not None:
                cached_body = (
                    raw.decode("utf-8")
                    if isinstance(raw, (bytes, bytearray))
                    else str(raw)
                )
        except Exception as exc:  # noqa: BLE001
            log.warning("robots.cache_get_failed", host=host, error=str(exc))

    # 2. On miss, fetch + cache
    if cached_body is None:
        body = await _fetch_robots_txt(host, scheme, proxy)
        if body is None:
            # Fetch failed; fail-open AND don't poison the cache.
            return True
        cached_body = body
        if redis is not None:
            try:
                await redis.set(
                    _redis_key(host), cached_body, ex=_TTL_SECONDS
                )
            except Exception as exc:  # noqa: BLE001
                log.warning(
                    "robots.cache_set_failed", host=host, error=str(exc)
                )

    # 3. Parse + decide
    if not cached_body.strip():
        return True  # empty / 404 → allow

    parser = _parse(cached_body, f"{scheme}://{host}/robots.txt")
    # ``can_fetch`` matches both the bot name and the wildcard ``*``.
    return bool(parser.can_fetch(_BOT_NAME, url))


async def ensure_allowed(
    url: str, *, redis: Any = None, proxy: str | None = None
) -> None:
    """Raise :class:`BotDisallowed` if robots.txt disallows the URL.

    Convenience wrapper for callers that prefer exception flow over
    bool checking. Fail-open semantics inherited from ``is_allowed``.
    """
    if not await is_allowed(url, redis=redis, proxy=proxy):
        host = urlparse(url).hostname or ""
        log.info("robots.disallowed", host=host, url=url[:200])
        raise BotDisallowed(url, host)


__all__ = [
    "BotDisallowed",
    "ensure_allowed",
    "is_allowed",
]
