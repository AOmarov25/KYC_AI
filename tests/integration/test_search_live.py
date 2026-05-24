"""Integration tests for kycai.tools.search — live SearXNG + Jina.

Requires:
  - RUN_INTEGRATION=1
  - kyc-searxng container up and reachable on 127.0.0.1:8888
    (``docker compose up -d searxng``)
  - outbound HTTPS to https://r.jina.ai (Jina Reader)

Skipped by default so the unit suite stays hermetic.
"""

from __future__ import annotations

import os

import pytest

from kycai.tools.search import (
    web_fetch,
    web_search,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("RUN_INTEGRATION") != "1",
        reason="RUN_INTEGRATION=1 required",
    ),
]


@pytest.fixture(autouse=True)
def _settings_override(monkeypatch):
    """Point searxng at the host-mapped port, keep other defaults."""
    from kycai.config.settings import get_settings
    from kycai.tools import search as s_mod

    s = get_settings()
    # Shadow only the url (tests may run outside the docker network).
    monkeypatch.setattr(
        s_mod,
        "get_settings",
        lambda: type("S", (), {**vars(s), "searxng_base_url": "http://127.0.0.1:8888"})(),
    )


async def test_crypto_price_query_returns_finance_sites():
    """Phase 5.4 regression — RU crypto queries must land on finance/
    exchange domains, not gaming forums or mining hardware threads
    (smoke caught 'курс эфира' routing to Eternium + bricked RX 480).
    """
    from urllib.parse import urlparse

    from kycai.tools.search import web_search

    results = await web_search("курс эфира сейчас", max_results=5)
    assert results, "SearXNG returned empty for crypto price query"
    domains = {urlparse(r.url).netloc.lower() for r in results}
    known_finance = {
        "coinmarketcap.com",
        "www.coingecko.com",
        "coingecko.com",
        "ru.tradingview.com",
        "www.binance.com",
        "binance.com",
        "www.okx.com",
        "okx.com",
        "ru.investing.com",
        "investing.com",
        "www.bitmex.com",
        "www.coinbase.com",
        "coinbase.com",
    }
    assert domains & known_finance, f"no finance/exchange domains in top-5: {domains}"
    # Guard against game / mining hardware forums.
    forbidden = ("makingfun", "eternium", "rx-480", "bricked", "game", "mining")
    for r in results:
        low = r.url.lower() + " " + r.title.lower()
        assert not any(s in low for s in forbidden), (
            f"off-topic result leaked for crypto query: {r.title} | {r.url}"
        )


async def test_weather_query_ru_returns_weather_sites():
    """Phase 5.4 regression — 'погода в Казани' must not route to academic
    papers / archives. The weather-query engine hint in _searxng_search
    prepends '!general !bing' to keep SearXNG on the general category.
    """
    from urllib.parse import urlparse

    from kycai.tools.search import web_search

    results = await web_search("погода в казани сегодня", max_results=5)
    assert results, "SearXNG returned empty results for weather query"
    domains = {urlparse(r.url).netloc for r in results}
    # Require at least one known weather site.
    known_weather = {
        "yandex.ru",
        "www.gismeteo.ru",
        "gismeteo.ru",
        "www.meteoservice.ru",
        "meteoservice.ru",
        "world-weather.ru",
        "ru-meteo.ru",
        "www.accuweather.com",
        "accuweather.com",
    }
    assert domains & known_weather, f"no known weather sites in top-5: {domains}"
    # Guard against academic / archive routing.
    forbidden_substrings = ("mdpi.com", "springer", "journal", "books.google", "arxiv")
    for r in results:
        assert not any(s in r.url.lower() for s in forbidden_substrings), (
            f"academic/archive URL leaked into weather results: {r.url}"
        )


async def test_searxng_live_returns_results():
    results = await web_search("anthropic claude", max_results=5)
    assert len(results) >= 3, f"expected ≥3 results, got {len(results)}"
    # Every result must have a non-empty url and title.
    for r in results:
        assert r.url.startswith("http")
        assert r.title.strip()
    # SearXNG engines should be tagged.
    assert any(r.engine.startswith("searxng:") for r in results)


def _host_dns_sinkholes_public() -> bool:
    """Detect hosts where systemd-resolved maps public domains to TEST-NET-2.

    On such hosts :func:`kycai.security.is_safe_url` correctly refuses
    the resulting 198.18.x address as private — blocking the fetch before
    it ever reaches Jina. That's a deliberate security guarantee, not a
    bug, but it means the live Jina test can only run on hosts with a
    normal public DNS path.
    """
    import socket

    try:
        ip = socket.gethostbyname("github.com")
    except OSError:
        return True
    return ip.startswith("198.18.") or ip.startswith("198.19.")


@pytest.mark.skipif(
    _host_dns_sinkholes_public(),
    reason="host DNS sinkholes public domains into TEST-NET-2; is_safe_url blocks fetch by design",
)
async def test_jina_fetch_live_github():
    md = await web_fetch("https://github.com/anthropics/anthropic-sdk-python", max_chars=20_000)
    assert len(md) >= 500, f"expected >=500 chars, got {len(md)}"
    # Jina Reader emits markdown — basic sanity check on content.
    assert "anthropic" in md.lower()
