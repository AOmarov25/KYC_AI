"""Helper for HTTP fetches routed through the kyc-tor SOCKS5 proxy.

Used internally by ``kycai.onion.client`` and (later) anywhere we
need a one-off Tor-routed fetch from the bot side itself. Most
darknet OSINT goes through ``kyc-onion`` which has its own Tor wiring;
this helper covers the rare case where the bot wants to verify a
single .onion URL is alive without spinning up the full pipeline.

Default Tor socket
------------------

  socks5h://kyc-tor:9050

The ``socks5h://`` (NOT ``socks5://``) scheme matters: the ``h``
makes httpx forward the hostname to Tor unresolved, which is required
for ``.onion`` hostnames since they can only be resolved inside the
Tor network.

Identity rotation
-----------------

Out of scope for v1 — single circuit reused across calls. If we ever
need rotation we'll wire ``stem`` to talk to ``kyc-tor:9051`` (Control
port). For now the trade-off is simplicity over evasiveness, which
matches the project's overall "honest crawler" stance.
"""

from __future__ import annotations

from typing import Any, Final

import httpx
import structlog

log = structlog.get_logger(__name__)


_DEFAULT_SOCKS_URL: Final[str] = "socks5h://kyc-tor:9050"
_DEFAULT_TIMEOUT: Final[httpx.Timeout] = httpx.Timeout(
    connect=15.0, read=60.0, write=10.0, pool=10.0
)
_DEFAULT_HEADERS: Final[dict[str, str]] = {
    # Honest UA — same convention as the rest of our stack. Most
    # .onion sites don't filter by UA, but those that do (e.g.
    # threat-intel honeypots) get to see exactly who we are.
    "User-Agent": "KycAI-Onion/1.0 (+https://kycai.net; darknet-osint-bot)",
}


def make_tor_client(
    *,
    timeout: httpx.Timeout | None = None,
    proxy: str | None = None,
) -> httpx.AsyncClient:
    """Build an ``httpx.AsyncClient`` pre-configured for Tor.

    The client follows redirects (most .onion sites use them
    aggressively for traffic shaping). Caller is responsible for
    closing it via ``async with`` or explicit ``await client.aclose()``.
    """
    return httpx.AsyncClient(
        timeout=timeout or _DEFAULT_TIMEOUT,
        trust_env=False,
        follow_redirects=True,
        proxy=proxy or _DEFAULT_SOCKS_URL,
        headers=_DEFAULT_HEADERS,
    )


async def head_check(url: str, *, timeout: float = 30.0) -> bool:
    """Quick HEAD probe to see if a .onion URL is reachable.

    Returns True on any 2xx/3xx status, False on errors / timeouts.
    Used by the Telegram handler to verify a user-supplied .onion URL
    before launching the full ``/onionKyc_dive`` pipeline.
    """
    t = httpx.Timeout(connect=10.0, read=timeout, write=5.0, pool=5.0)
    try:
        async with make_tor_client(timeout=t) as client:
            resp = await client.head(url)
        return 200 <= resp.status_code < 400
    except (httpx.HTTPError, OSError) as exc:
        log.info("tor_client.head_check_failed", url=url[:120], error=str(exc))
        return False


__all__ = ["head_check", "make_tor_client"]
