"""Phase 5.5 — weather_fetch tool tests."""

from __future__ import annotations

import httpx
import pytest

from kycai.tools import weather as w_mod
from kycai.tools.weather import (
    WEATHER_INTENT_PATTERNS,
    WeatherFetchError,
    is_weather_intent,
    weather_fetch,
)


# ── intent detection ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "q, expected",
    [
        ("погода в москве", True),
        ("температура в Казани сейчас", True),
        ("weather in Tokyo", True),
        ("temperature NYC today", True),
        ("forecast Berlin", True),
        ("прогноз погоды на завтра", True),
        # negatives
        ("что такое рекурсия", False),
        ("курс биткоина", False),
        ("hello world", False),
    ],
)
def test_is_weather_intent(q: str, expected: bool) -> None:
    assert is_weather_intent(q) == expected


def test_pattern_list_non_empty() -> None:
    assert len(WEATHER_INTENT_PATTERNS) >= 5


# ── weather_fetch with mocked httpx ──────────────────────────────────────────


def _wttr_sample(temp_c: int = 5, condition_ru: str = "дождь") -> dict:
    return {
        "current_condition": [
            {
                "temp_C": str(temp_c),
                "FeelsLikeC": str(temp_c - 2),
                "humidity": "90",
                "windspeedKmph": "15",
                "weatherDesc": [{"value": "rain"}],
                "lang_ru": [{"value": condition_ru}],
            }
        ]
    }


@pytest.fixture(autouse=True)
def _stub_settings(monkeypatch):
    class S:
        telegram_proxy_url = ""

    monkeypatch.setattr(w_mod, "get_settings", lambda: S())


def _patch(monkeypatch, handler):
    transport = httpx.MockTransport(handler)
    orig = httpx.AsyncClient.__init__

    def new_init(self, *a, **kw):
        kw["transport"] = transport
        kw.pop("trust_env", None)
        kw.pop("proxy", None)
        orig(self, *a, **kw)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", new_init)


async def test_wttr_happy_path(monkeypatch):
    def handler(r: httpx.Request) -> httpx.Response:
        assert r.url.host == "wttr.in"
        return httpx.Response(200, json=_wttr_sample(temp_c=4, condition_ru="лёгкий дождь"))

    _patch(monkeypatch, handler)
    out = await weather_fetch("Kazan")
    assert out["temp_c"] == 4
    assert out["condition"] == "лёгкий дождь"
    assert out["source"] == "wttr.in"
    assert "wttr.in/Kazan" in out["source_url"]


async def test_wttr_fail_open_meteo_fallback(monkeypatch):
    def handler(r: httpx.Request) -> httpx.Response:
        if r.url.host == "wttr.in":
            return httpx.Response(503, text="upstream down")
        if r.url.host == "geocoding-api.open-meteo.com":
            return httpx.Response(
                200,
                json={"results": [{"latitude": 55.8, "longitude": 49.1, "name": "Kazan"}]},
            )
        if r.url.host == "api.open-meteo.com":
            return httpx.Response(
                200,
                json={
                    "current": {
                        "temperature_2m": 4.4,
                        "apparent_temperature": 2.1,
                        "relative_humidity_2m": 88,
                        "wind_speed_10m": 5.0,
                        "weather_code": 61,
                    }
                },
            )
        return httpx.Response(599)

    _patch(monkeypatch, handler)
    out = await weather_fetch("Kazan")
    assert out["source"] == "open-meteo"
    assert out["temp_c"] == 4  # rounded from 4.4
    assert "open-meteo" in out["source_url"]


async def test_both_fail_raises(monkeypatch):
    def handler(r: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    _patch(monkeypatch, handler)
    with pytest.raises(WeatherFetchError):
        await weather_fetch("Nowhereville")


async def test_empty_location_raises():
    with pytest.raises(WeatherFetchError):
        await weather_fetch("")


async def test_nonstring_location_raises():
    with pytest.raises(WeatherFetchError):
        await weather_fetch(None)  # type: ignore[arg-type]
