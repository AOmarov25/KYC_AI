"""Direct weather API tool — wttr.in primary, Open-Meteo fallback.

Phase 5.5 Bug A: Jina Reader / Trafilatura cannot scrape JS-rendered
weather widgets (yandex.ru/pogoda, gismeteo.ru). Both return skeleton
HTML without temperature values, so the LLM ends up hallucinating from
thin markup. wttr.in provides an unauthenticated JSON API that returns
real data; Open-Meteo is the no-key fallback if wttr.in 429s or times
out.

Heuristic layer (agent_loop / prompts): when a query mentions weather,
the system prompt tells the model to call ``weather_fetch`` INSTEAD of
``web_search``/``web_fetch`` for the freshness question.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

import httpx
import structlog

from kycai.config.settings import get_settings

log = structlog.get_logger(__name__)

# Weather intent detection — used by system_prompts.py to enable the
# "prefer weather_fetch" nudge in the system message.
WEATHER_INTENT_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\bпогод[ауыеой]\b",
        r"\bтемператур[аыеойу]\b",
        r"\bweather\b",
        r"\btemp(?:erature)?\b",
        r"\bforecast\b",
        r"\bфорекаст\b",
        r"\bпрогноз\s+погоды\b",
    )
)


def is_weather_intent(q: str) -> bool:
    return any(p.search(q) for p in WEATHER_INTENT_PATTERNS)


class WeatherFetchError(RuntimeError):
    """Both wttr.in and Open-Meteo failed or returned unparseable data."""


_TIMEOUT = httpx.Timeout(connect=5.0, read=12.0, write=5.0, pool=5.0)


async def _fetch_wttr(location: str, proxy: str | None) -> dict[str, Any]:
    url = f"https://wttr.in/{quote(location)}?format=j1&lang=ru"
    async with httpx.AsyncClient(
        timeout=_TIMEOUT, trust_env=False, proxy=proxy, follow_redirects=True
    ) as c:
        r = await c.get(url, headers={"User-Agent": "kycai/1.0"})
        r.raise_for_status()
        data = r.json()
    current = data["current_condition"][0]
    desc = current.get("lang_ru") or current.get("weatherDesc") or []
    condition = (desc[0]["value"] if desc else "").strip()
    return {
        "location": location,
        "temp_c": int(current["temp_C"]),
        "feels_like_c": int(current["FeelsLikeC"]),
        "condition": condition,
        "humidity_pct": int(current["humidity"]),
        "wind_kmh": int(current["windspeedKmph"]),
        "source": "wttr.in",
        "source_url": f"https://wttr.in/{quote(location)}",
    }


async def _fetch_open_meteo(location: str, proxy: str | None) -> dict[str, Any]:
    """Fallback — Open-Meteo geocoding + forecast, no API key required.

    Two-hop: geocode the location string → lat/lon → fetch current_weather.
    """
    async with httpx.AsyncClient(
        timeout=_TIMEOUT, trust_env=False, proxy=proxy, follow_redirects=True
    ) as c:
        geo = await c.get(
            "https://geocoding-api.open-meteo.com/v1/search",
            params={"name": location, "count": 1, "language": "ru", "format": "json"},
        )
        geo.raise_for_status()
        geoj = geo.json()
        results = geoj.get("results") or []
        if not results:
            raise WeatherFetchError(f"open-meteo: no geocoding match for {location!r}")
        g = results[0]
        lat, lon, resolved = g["latitude"], g["longitude"], g.get("name", location)

        fc = await c.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": lat,
                "longitude": lon,
                "current": "temperature_2m,relative_humidity_2m,apparent_temperature,wind_speed_10m,weather_code",
                "timezone": "auto",
            },
        )
        fc.raise_for_status()
        cur = fc.json().get("current", {})

    return {
        "location": resolved,
        "temp_c": round(cur.get("temperature_2m", 0)),
        "feels_like_c": round(cur.get("apparent_temperature", 0)),
        "condition": f"WMO code {cur.get('weather_code', 'n/a')}",
        "humidity_pct": round(cur.get("relative_humidity_2m", 0)),
        "wind_kmh": round(cur.get("wind_speed_10m", 0) * 3.6),
        "source": "open-meteo",
        "source_url": f"https://open-meteo.com/?latitude={lat}&longitude={lon}",
    }


async def weather_fetch(location: str) -> dict[str, Any]:
    """Fetch current weather. Tries wttr.in first, Open-Meteo as fallback."""
    if not isinstance(location, str) or not location.strip():
        raise WeatherFetchError("empty location")
    proxy = get_settings().telegram_proxy_url or None
    try:
        return await _fetch_wttr(location, proxy)
    except (httpx.HTTPError, KeyError, ValueError, IndexError) as exc:
        log.warning("weather.wttr.failed", location=location, error=str(exc))

    try:
        return await _fetch_open_meteo(location, proxy)
    except (httpx.HTTPError, KeyError, ValueError, IndexError) as exc:
        log.warning("weather.open_meteo.failed", location=location, error=str(exc))
        raise WeatherFetchError(f"both wttr.in and open-meteo failed for {location!r}") from exc
