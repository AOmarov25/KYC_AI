"""Ground-truth adapters for the Phase 6A eval pipeline.

Each adapter is a thin async wrapper over a free, keyless external API:

* :func:`fetch_coingecko_usd` — primary-with-fallback crypto price.
  Tries :func:`fetch_binance_usd` first (Binance public API, no key,
  1200 req/min, covers all crypto cases in the eval dataset) and
  falls back to CoinGecko when Binance doesn't have the symbol or
  the request fails. This chain replaces the previous keyless
  CoinGecko-only path, which was 429'd for ~7 of 10 crypto cases on
  every eval run.
* :func:`fetch_open_meteo_c`  — forecast current.temperature_2m
* :func:`fetch_wikipedia_extract` — page/summary extract (first paragraph)

All live behind ``settings.telegram_proxy_url`` if set (Mihomo) so
geo-blocks don't bite. CoinGecko additionally honors
``settings.coingecko_api_key`` when set — lifts the keyless
rate-limit ceiling to Demo-tier 30 req/min.

Each adapter returns ``None`` (not raises) on transient failure —
the eval runner records failure and continues rather than crashing the
whole batch.
"""

from __future__ import annotations

import asyncio
from urllib.parse import quote

import httpx
import structlog

from kycai.config.settings import get_settings

log = structlog.get_logger(__name__)

_TIMEOUT = httpx.Timeout(connect=5.0, read=10.0, write=5.0, pool=5.0)


def _proxy() -> str | None:
    return get_settings().telegram_proxy_url or None


# CoinGecko slug → Binance spot symbol (quoted in USDT; sufficient for
# USD ground-truth within the eval's 5% tolerance since USDT ≈ $1.00).
# Stablecoins themselves don't trade as XUSDT pairs, so they're
# hard-coded to 1.00 — matches CoinGecko's published value for the
# eval dataset.
_BINANCE_SYMBOLS: dict[str, str] = {
    "bitcoin": "BTCUSDT",
    "ethereum": "ETHUSDT",
    "solana": "SOLUSDT",
    "binancecoin": "BNBUSDT",
    "ripple": "XRPUSDT",
    "cardano": "ADAUSDT",
    "dogecoin": "DOGEUSDT",
    "polkadot": "DOTUSDT",
    "tron": "TRXUSDT",
    "avalanche-2": "AVAXUSDT",
    "chainlink": "LINKUSDT",
    "litecoin": "LTCUSDT",
    "matic-network": "MATICUSDT",
    "uniswap": "UNIUSDT",
    "shiba-inu": "SHIBUSDT",
}

_STABLECOINS_USD_1: set[str] = {"tether", "usd-coin", "dai", "usdc", "busd"}


async def fetch_binance_usd(coin_id: str) -> float | None:
    """Binance public spot price in USD(T) — free, no API key required.

    Binance serves ~1200 req/min to unauthenticated clients and covers
    every mainstream crypto in the eval dataset. For stablecoins the
    adapter returns a hard-coded 1.00 since USDT pairs against itself
    aren't quoted.

    Returns ``None`` when the coin isn't in the mapping (caller should
    then fall back to CoinGecko) or when the request fails.
    """
    slug = coin_id.lower()
    if slug in _STABLECOINS_USD_1:
        return 1.0
    symbol = _BINANCE_SYMBOLS.get(slug)
    if symbol is None:
        return None
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT, trust_env=False, proxy=_proxy()) as c:
            r = await c.get(
                "https://api.binance.com/api/v3/ticker/price",
                params={"symbol": symbol},
            )
            r.raise_for_status()
            data = r.json()
        price = data.get("price")
        if price is None:
            return None
        return float(price)
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        log.warning(
            "eval.binance.failed",
            coin_id=coin_id,
            symbol=symbol,
            error=f"{type(exc).__name__}: {exc}",
        )
        return None


async def fetch_coingecko_usd(
    coin_id: str, *, max_attempts: int = 3, base_delay: float = 2.0
) -> float | None:
    """Crypto USD price with a Binance-primary / CoinGecko-fallback chain.

    Kept under the legacy ``fetch_coingecko_usd`` name so the runner /
    tests don't need to know there's more than one provider. Chain:

    1. :func:`fetch_binance_usd` — free, no key, 1200 req/min. Covers
       every crypto in the eval dataset.
    2. CoinGecko simple/price endpoint — the original keyless/Demo
       path, with exponential backoff and optional ``x-cg-demo-api-key``
       when ``settings.coingecko_api_key`` is set.

    Either provider returning a price short-circuits the chain. Both
    failing returns ``None`` so the runner can mark the case skipped.
    """
    primary = await fetch_binance_usd(coin_id)
    if primary is not None:
        return primary

    # CoinGecko fallback — kept for (a) coins not in the Binance mapping
    # and (b) the operator who does provision a CoinGecko key later.
    api_key = (get_settings().coingecko_api_key or "").strip()
    headers = {"x-cg-demo-api-key": api_key} if api_key else {}

    last_error: str = "no_attempt"
    for attempt in range(max_attempts):
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT, trust_env=False, proxy=_proxy()) as c:
                r = await c.get(
                    "https://api.coingecko.com/api/v3/simple/price",
                    params={"ids": coin_id, "vs_currencies": "usd"},
                    headers=headers,
                )
                r.raise_for_status()
                data = r.json()
            price = (data.get(coin_id) or {}).get("usd")
            if price is not None:
                return float(price)
            last_error = f"missing_usd_for_{coin_id}"
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            log.warning(
                "eval.coingecko.attempt_failed",
                attempt=attempt + 1,
                coin_id=coin_id,
                error=last_error,
                api_key_present=bool(api_key),
            )

        if attempt < max_attempts - 1:
            await asyncio.sleep(base_delay * (2**attempt))

    log.warning("eval.coingecko.all_attempts_exhausted", coin_id=coin_id, last_error=last_error)
    return None


async def fetch_open_meteo_c(lat: float, lon: float) -> float | None:
    """Open-Meteo current temperature in °C."""
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT, trust_env=False, proxy=_proxy()) as c:
            r = await c.get(
                "https://api.open-meteo.com/v1/forecast",
                params={
                    "latitude": lat,
                    "longitude": lon,
                    "current": "temperature_2m",
                },
            )
            r.raise_for_status()
            return float(r.json()["current"]["temperature_2m"])
    except Exception as exc:
        log.warning("eval.open_meteo.failed", lat=lat, lon=lon, error=str(exc))
        return None


async def fetch_wikipedia_extract(title: str, *, lang: str = "en") -> str | None:
    """Wikipedia REST /page/summary extract (first paragraph).

    Returns the plain-text extract or None on failure. ``title`` is the
    canonical URL-encoded article title (e.g. ``"Quicksort"``).
    """
    try:
        async with httpx.AsyncClient(
            timeout=_TIMEOUT, trust_env=False, proxy=_proxy(), follow_redirects=True
        ) as c:
            r = await c.get(
                f"https://{lang}.wikipedia.org/api/rest_v1/page/summary/{quote(title)}",
                headers={"User-Agent": "kycai-eval/1.0"},
            )
            r.raise_for_status()
            extract = r.json().get("extract")
            if not isinstance(extract, str) or not extract.strip():
                return None
            return extract
    except Exception as exc:
        log.warning("eval.wikipedia.failed", title=title, error=str(exc))
        return None
