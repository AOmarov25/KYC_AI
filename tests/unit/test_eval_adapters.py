"""Phase 6A — ground-truth adapter tests (mocked + optional live)."""

from __future__ import annotations

import os

import httpx
import pytest

from kycai.eval import adapters


def _patch(monkeypatch, handler):
    transport = httpx.MockTransport(handler)
    orig = httpx.AsyncClient.__init__

    def new_init(self, *a, **kw):
        kw["transport"] = transport
        kw.pop("trust_env", None)
        kw.pop("proxy", None)
        orig(self, *a, **kw)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", new_init)


@pytest.fixture(autouse=True)
def _stub_settings(monkeypatch):
    class S:
        telegram_proxy_url = ""
        coingecko_api_key = ""

    monkeypatch.setattr(adapters, "get_settings", lambda: S())


# ── CoinGecko ────────────────────────────────────────────────────────────────


async def test_coingecko_happy_path(monkeypatch):
    """Chain falls through to CoinGecko when Binance upstream is down."""

    def handler(r: httpx.Request) -> httpx.Response:
        if r.url.host == "api.binance.com":
            return httpx.Response(500, text="binance down")
        assert "coingecko" in r.url.host
        return httpx.Response(200, json={"bitcoin": {"usd": 76000}})

    _patch(monkeypatch, handler)
    price = await adapters.fetch_coingecko_usd("bitcoin")
    assert price == 76000.0


async def test_coingecko_http_error_returns_none(monkeypatch):
    """Both providers return 500/5xx → chain returns None (skipped)."""

    def handler(r: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    _patch(monkeypatch, handler)
    # Force 1 attempt so the test doesn't stall on backoff sleeps.
    assert await adapters.fetch_coingecko_usd("bitcoin", max_attempts=1) is None


async def test_coingecko_retry_recovers_on_second_attempt(monkeypatch):
    """CoinGecko transient 503 recovers on retry after Binance is out."""
    cg_calls = {"n": 0}

    def handler(r: httpx.Request) -> httpx.Response:
        if r.url.host == "api.binance.com":
            return httpx.Response(500, text="binance down")
        cg_calls["n"] += 1
        if cg_calls["n"] == 1:
            return httpx.Response(503, text="Service Unavailable")
        return httpx.Response(200, json={"bitcoin": {"usd": 76000}})

    _patch(monkeypatch, handler)
    price = await adapters.fetch_coingecko_usd("bitcoin", max_attempts=3, base_delay=0.01)
    assert price == 76000.0
    assert cg_calls["n"] == 2


async def test_coingecko_all_attempts_fail_returns_none(monkeypatch):
    """CoinGecko fallback also 5xx on every retry → None, marked skipped."""
    cg_calls = {"n": 0}

    def handler(r: httpx.Request) -> httpx.Response:
        if r.url.host == "api.binance.com":
            return httpx.Response(500, text="binance down")
        cg_calls["n"] += 1
        return httpx.Response(503, text="still down")

    _patch(monkeypatch, handler)
    price = await adapters.fetch_coingecko_usd("bitcoin", max_attempts=3, base_delay=0.01)
    assert price is None
    assert cg_calls["n"] == 3


async def test_coingecko_missing_coin_returns_none(monkeypatch):
    """Uses an unknown slug so Binance short-circuits to None without
    a network hit; CoinGecko then responds with the key absent."""

    def handler(r: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={})  # coin not in response

    _patch(monkeypatch, handler)
    assert await adapters.fetch_coingecko_usd("notacoin") is None


async def test_coingecko_without_api_key_sends_no_auth_header(monkeypatch):
    """Keyless path — no x-cg-demo-api-key header."""
    seen_headers: dict[str, str] = {}

    def handler(r: httpx.Request) -> httpx.Response:
        seen_headers.update(r.headers)
        return httpx.Response(200, json={"bitcoin": {"usd": 76000}})

    _patch(monkeypatch, handler)
    await adapters.fetch_coingecko_usd("bitcoin")
    # Case-insensitive: httpx normalizes header names to lowercase.
    assert "x-cg-demo-api-key" not in {k.lower() for k in seen_headers}


async def test_coingecko_with_api_key_sends_demo_header(monkeypatch):
    """When settings.coingecko_api_key is set, the Demo header is attached."""

    class S:
        telegram_proxy_url = ""
        coingecko_api_key = "CG-testkey-abc123"

    monkeypatch.setattr(adapters, "get_settings", lambda: S())

    seen_headers: dict[str, str] = {}

    def handler(r: httpx.Request) -> httpx.Response:
        seen_headers.update(r.headers)
        return httpx.Response(200, json={"bitcoin": {"usd": 76000}})

    _patch(monkeypatch, handler)
    price = await adapters.fetch_coingecko_usd("bitcoin")
    assert price == 76000.0
    # httpx lowercases header names — find ours case-insensitively.
    lc = {k.lower(): v for k, v in seen_headers.items()}
    assert lc.get("x-cg-demo-api-key") == "CG-testkey-abc123"


async def test_binance_happy_path(monkeypatch):
    """Binance primary path returns USD(T) price for mainstream slugs."""

    def handler(r: httpx.Request) -> httpx.Response:
        assert r.url.host == "api.binance.com"
        assert r.url.params.get("symbol") == "BTCUSDT"
        return httpx.Response(200, json={"symbol": "BTCUSDT", "price": "76123.45"})

    _patch(monkeypatch, handler)
    assert await adapters.fetch_binance_usd("bitcoin") == pytest.approx(76123.45)


async def test_binance_unknown_coin_returns_none(monkeypatch):
    """Slugs outside _BINANCE_SYMBOLS short-circuit to None without
    hitting the network — callers then try CoinGecko."""
    calls: list[int] = []

    def handler(r: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, json={})

    _patch(monkeypatch, handler)
    assert await adapters.fetch_binance_usd("obscure-altcoin-99") is None
    assert calls == []  # no network hit for unknown slug


async def test_binance_stablecoin_returns_one():
    """USDT and friends don't trade as XUSDT pairs — hard-coded $1.00."""
    assert await adapters.fetch_binance_usd("tether") == 1.0
    assert await adapters.fetch_binance_usd("usd-coin") == 1.0


async def test_binance_http_error_returns_none(monkeypatch):
    def handler(r: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    _patch(monkeypatch, handler)
    assert await adapters.fetch_binance_usd("bitcoin") is None


async def test_coingecko_fallback_used_when_binance_unknown(monkeypatch):
    """Chain behaviour: Binance short-circuits for unknown slug →
    CoinGecko is consulted and returns the price."""
    calls: dict[str, int] = {"coingecko": 0}

    def handler(r: httpx.Request) -> httpx.Response:
        if r.url.host == "api.coingecko.com":
            calls["coingecko"] += 1
            return httpx.Response(
                200, json={"obscure-altcoin-99": {"usd": 0.042}}
            )
        raise AssertionError(f"unexpected host: {r.url.host}")

    _patch(monkeypatch, handler)
    price = await adapters.fetch_coingecko_usd("obscure-altcoin-99")
    assert price == pytest.approx(0.042)
    assert calls["coingecko"] == 1


async def test_binance_primary_short_circuits_coingecko(monkeypatch):
    """When Binance gives a price, CoinGecko is never contacted."""
    calls: dict[str, int] = {"binance": 0, "coingecko": 0}

    def handler(r: httpx.Request) -> httpx.Response:
        if r.url.host == "api.binance.com":
            calls["binance"] += 1
            return httpx.Response(200, json={"symbol": "ETHUSDT", "price": "2315.00"})
        if r.url.host == "api.coingecko.com":
            calls["coingecko"] += 1
            return httpx.Response(200, json={"ethereum": {"usd": 9999}})
        raise AssertionError(f"unexpected host: {r.url.host}")

    _patch(monkeypatch, handler)
    price = await adapters.fetch_coingecko_usd("ethereum")
    assert price == 2315.00
    assert calls["binance"] == 1
    assert calls["coingecko"] == 0


async def test_coingecko_api_key_whitespace_is_stripped(monkeypatch):
    """Env values often come with trailing newlines; empty-after-strip = keyless."""

    class S:
        telegram_proxy_url = ""
        coingecko_api_key = "   "  # whitespace only

    monkeypatch.setattr(adapters, "get_settings", lambda: S())

    seen_headers: dict[str, str] = {}

    def handler(r: httpx.Request) -> httpx.Response:
        seen_headers.update(r.headers)
        return httpx.Response(200, json={"bitcoin": {"usd": 76000}})

    _patch(monkeypatch, handler)
    await adapters.fetch_coingecko_usd("bitcoin")
    assert "x-cg-demo-api-key" not in {k.lower() for k in seen_headers}


# ── Open-Meteo ───────────────────────────────────────────────────────────────


async def test_open_meteo_happy_path(monkeypatch):
    def handler(r: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"current": {"temperature_2m": 5.2}})

    _patch(monkeypatch, handler)
    t = await adapters.fetch_open_meteo_c(55.796, 49.106)
    assert t == 5.2


async def test_open_meteo_missing_current_returns_none(monkeypatch):
    def handler(r: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"current": {}})

    _patch(monkeypatch, handler)
    assert await adapters.fetch_open_meteo_c(0, 0) is None


# ── Wikipedia ────────────────────────────────────────────────────────────────


async def test_wikipedia_happy_path(monkeypatch):
    def handler(r: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"extract": "Quicksort is an in-place sorting algorithm."})

    _patch(monkeypatch, handler)
    text = await adapters.fetch_wikipedia_extract("Quicksort")
    assert text and "Quicksort" in text


async def test_wikipedia_404_returns_none(monkeypatch):
    def handler(r: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    _patch(monkeypatch, handler)
    assert await adapters.fetch_wikipedia_extract("Nonexistent_Page") is None


async def test_wikipedia_empty_extract_returns_none(monkeypatch):
    def handler(r: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"extract": ""})

    _patch(monkeypatch, handler)
    assert await adapters.fetch_wikipedia_extract("x") is None


# ── live (skipped unless RUN_LIVE_EVAL=1) ───────────────────────────────────


_LIVE_MARK = pytest.mark.skipif(
    os.environ.get("RUN_LIVE_EVAL") != "1", reason="RUN_LIVE_EVAL=1 required"
)


@_LIVE_MARK
async def test_coingecko_live_bitcoin():
    price = await adapters.fetch_coingecko_usd("bitcoin")
    assert price is not None
    # Very loose sanity range.
    assert 10_000 < price < 500_000


@_LIVE_MARK
async def test_open_meteo_live_kazan():
    t = await adapters.fetch_open_meteo_c(55.796, 49.106)
    assert t is not None
    assert -60 < t < 60


@_LIVE_MARK
async def test_wikipedia_live_quicksort():
    text = await adapters.fetch_wikipedia_extract("Quicksort")
    assert text
    assert "sort" in text.lower()
