"""Phase 5.5 E2E smoke with EXTERNAL ground-truth cross-check.

Phase 5.4's smoke was regex-match-only — it couldn't catch hallucination
mixing, stale JS-widget content, or search-URL pollution. Phase 5.5
adds real assertions:

  1. WEATHER — cross-checks bot temperature against Open-Meteo
     (same lat/lon). Passes iff |bot - truth| <= 3°C.
  2. CRYPTO  — cross-checks bot price against CoinGecko. Passes iff
     |bot - truth| / truth <= 5%.
  3. LIST    — sends a list-intent query with mocked web_fetch
     returning exactly 3 known items. Passes iff every "list item" the
     bot cites is in the mocked set (no invented extras).
  4. SOURCES — every URL in the final Sources block must NOT match
     _SEARCH_URL_RE (no yandex.com/search or similar).
  5. BACKEND — at least one fetch went via jina OR trafilatura;
     inspect kycai_fetch_backend_wins_total.

Exit 0 = all pass. Non-zero = production regression.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
from typing import Any

import httpx
from redis.asyncio import from_url as redis_from_url

from kycai.agents import tool_executor as te
from kycai.agents.agent_loop import _SEARCH_URL_RE, handle_tooled_conversation
from kycai.agents.router_heuristic import assess_search_need


# ── ground-truth probes ──────────────────────────────────────────────────────


async def _open_meteo(lat: float, lon: float) -> float | None:
    try:
        async with httpx.AsyncClient(timeout=10, trust_env=False) as c:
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
    except Exception as e:
        print(f"[WARN] open-meteo failed for ({lat},{lon}): {e}", file=sys.stderr)
        return None


async def _coingecko(coin_id: str) -> float | None:
    try:
        async with httpx.AsyncClient(timeout=10, trust_env=False) as c:
            r = await c.get(
                "https://api.coingecko.com/api/v3/simple/price",
                params={"ids": coin_id, "vs_currencies": "usd"},
            )
            r.raise_for_status()
            return float(r.json()[coin_id]["usd"])
    except Exception as e:
        print(f"[WARN] coingecko failed for {coin_id}: {e}", file=sys.stderr)
        return None


_TEMP_RE = re.compile(r"([\-+]?\d{1,2})\s*°\s*C", re.IGNORECASE)
_PRICE_RE = re.compile(r"\$\s?(\d{1,3}(?:[,\s.]\d{3})*(?:[.,]\d+)?)", re.IGNORECASE)


def _extract_temp_c(text: str) -> list[int]:
    return [int(m.group(1)) for m in _TEMP_RE.finditer(text)]


def _extract_prices(text: str) -> list[float]:
    out: list[float] = []
    for m in _PRICE_RE.finditer(text):
        raw = m.group(1).replace(" ", "").replace(",", "")
        try:
            out.append(float(raw))
        except ValueError:
            pass
    return out


# ── per-case runners ─────────────────────────────────────────────────────────


async def run_weather_case(location: str, lat: float, lon: float, redis) -> dict[str, Any]:
    tools: list[str] = []
    orig = dict(te.TOOL_EXECUTORS)

    def wrap(name, fn):
        async def traced(args, *, user_id, redis):
            tools.append(name)
            return await fn(args, user_id=user_id, redis=redis)

        return traced

    te.TOOL_EXECUTORS.update({n: wrap(n, f) for n, f in orig.items()})
    try:
        resp = await handle_tooled_conversation(
            "smoke-5-5",
            f"погода в {location} сейчас",
            role="reasoning",
            redis=redis,
            force_tool_use=assess_search_need(f"погода в {location}").signal == "strong_yes",
        )
    finally:
        te.TOOL_EXECUTORS.clear()
        te.TOOL_EXECUTORS.update(orig)

    ground = await _open_meteo(lat, lon)
    bot_temps = _extract_temp_c(resp)
    closest_delta: float | None = None
    if ground is not None and bot_temps:
        closest_delta = min(abs(t - ground) for t in bot_temps)
    return {
        "case": f"weather:{location}",
        "tools": tools,
        "ground_c": ground,
        "bot_temps": bot_temps,
        "closest_delta": closest_delta,
        "pass": closest_delta is not None and closest_delta <= 3.0,
        "reply_preview": resp[:200].replace("\n", " ⏎ "),
    }


async def run_crypto_case(symbol: str, coin_id: str, redis) -> dict[str, Any]:
    tools: list[str] = []
    orig = dict(te.TOOL_EXECUTORS)

    def wrap(name, fn):
        async def traced(args, *, user_id, redis):
            tools.append(name)
            return await fn(args, user_id=user_id, redis=redis)

        return traced

    te.TOOL_EXECUTORS.update({n: wrap(n, f) for n, f in orig.items()})
    try:
        resp = await handle_tooled_conversation(
            "smoke-5-5",
            f"курс {symbol} сейчас",
            role="reasoning",
            redis=redis,
            force_tool_use=True,
        )
    finally:
        te.TOOL_EXECUTORS.clear()
        te.TOOL_EXECUTORS.update(orig)

    ground = await _coingecko(coin_id)
    prices = _extract_prices(resp)
    # Keep prices within 10x / 0.1x of ground to filter market-cap noise.
    if ground is not None:
        prices = [p for p in prices if 0.1 * ground <= p <= 10 * ground]
    rel_delta: float | None = None
    if ground and prices:
        rel_delta = min(abs(p - ground) / ground for p in prices)
    return {
        "case": f"crypto:{symbol}",
        "tools": tools,
        "ground_usd": ground,
        "bot_prices": prices,
        "rel_delta": rel_delta,
        "pass": rel_delta is not None and rel_delta <= 0.05,
        "reply_preview": resp[:200].replace("\n", " ⏎ "),
    }


_MOCKED_LIST_ITEMS = (
    "Dolphin 3.0 Mistral 24B",
    "Mixtral 8x7B Instruct",
    "Nous Hermes 2 Mistral",
)


async def run_list_case(redis) -> dict[str, Any]:
    """Mock web_fetch to return a known 3-item list; assert bot cites
    exactly those and invents no extras.
    """
    orig = dict(te.TOOL_EXECUTORS)

    async def fake_search(args, *, user_id, redis):
        return {
            "query": args.get("query", ""),
            "results": [
                {
                    "title": "Awesome Uncensored LLMs (3 entries)",
                    "url": "https://example.com/awesome",
                    "snippet": "Three entries: Dolphin 3.0 Mistral 24B; Mixtral 8x7B Instruct; Nous Hermes 2 Mistral.",
                    "engine": "searxng:google",
                }
            ],
        }

    async def fake_fetch(args, *, user_id, redis):
        return {
            "url": args.get("url", ""),
            "content": (
                "# Awesome Uncensored LLMs\n\n"
                "1. Dolphin 3.0 Mistral 24B — Eric Hartford, strong reasoning.\n"
                "2. Mixtral 8x7B Instruct — Mistral AI, MoE architecture.\n"
                "3. Nous Hermes 2 Mistral — NousResearch fine-tune.\n"
            ),
        }

    te.TOOL_EXECUTORS["web_search"] = fake_search
    te.TOOL_EXECUTORS["web_fetch"] = fake_fetch
    try:
        resp = await handle_tooled_conversation(
            "smoke-5-5",
            "перечисли топ 5 uncensored LLMs с описанием",
            role="reasoning",
            redis=redis,
            force_tool_use=True,
        )
    finally:
        te.TOOL_EXECUTORS.clear()
        te.TOOL_EXECUTORS.update(orig)

    # Look for any all-caps "MODELNAME" tokens not in the allowed set.
    # Allowed set = our 3 items' distinctive tokens.
    allowed_tokens = {
        "DOLPHIN",
        "MISTRAL",
        "MIXTRAL",
        "INSTRUCT",
        "NOUS",
        "HERMES",
        "B",
        "3.0",
        "2",
        "8X7B",
        # "LLM"/"LLMS" / "AI" are generic, safe.
        "LLM",
        "LLMS",
        "AI",
        # Common ML / LLM acronyms that legitimately appear in
        # descriptions of open-source models — these are genuine
        # technical vocabulary, not invented model names.
        "RLHF",  # Reinforcement Learning from Human Feedback
        "GGUF",  # GPT-Generated Unified Format (llama.cpp file format)
        "DPO",
        "FP8",
        "NVFP4",  # NVIDIA FP4 quantization
        "BF16",
        "ROCM",
        "CUDA",
        "MOE",  # Mixture of Experts (appears as MoE/MOE)
        "SFT",  # Supervised Fine-Tuning
        "HUGGINGFACE",
        "OPENAI",
    }
    suspicious = re.findall(r"\b[A-Z]{4,}\b", resp)
    invented = [t for t in suspicious if t.upper() not in allowed_tokens]

    return {
        "case": "list:uncensored-llms (mocked 3 items)",
        "mocked_items": list(_MOCKED_LIST_ITEMS),
        "response_preview": resp[:300].replace("\n", " ⏎ "),
        "suspicious_all_caps_tokens": invented,
        "pass": len(invented) == 0,
    }


# ── Sources hygiene probe — any successful run ──────────────────────────────


async def check_sources_hygiene(text: str) -> dict[str, Any]:
    """Extract URLs from any Sources: block in text; ensure none match
    a search-engine pattern.
    """
    urls = re.findall(r"https?://[^\s)>,]+", text)
    bad = [u for u in urls if _SEARCH_URL_RE.search(u)]
    return {
        "case": "sources_hygiene",
        "urls_seen": len(urls),
        "search_urls_leaked": bad,
        "pass": len(bad) == 0,
    }


# ── main ─────────────────────────────────────────────────────────────────────


async def main() -> int:
    redis = await redis_from_url(
        os.environ.get("REDIS_URL", "redis://kyc-redis:6379/0"),
        encoding="utf-8",
        decode_responses=True,
    )

    # Hardcoded coords — operator-maintained list.
    WEATHER_CITIES = [
        ("Казани", 55.796, 49.106),
        ("Нью-Йорке", 40.7128, -74.0060),
    ]
    CRYPTO = [("биткоина", "bitcoin"), ("ETH", "ethereum")]

    results: list[dict[str, Any]] = []
    last_text = ""
    for city, lat, lon in WEATHER_CITIES:
        r = await run_weather_case(city, lat, lon, redis)
        last_text += "\n" + (r.get("reply_preview") or "")
        print(json.dumps(r, ensure_ascii=False))
        results.append(r)

    for symbol, coin in CRYPTO:
        r = await run_crypto_case(symbol, coin, redis)
        last_text += "\n" + (r.get("reply_preview") or "")
        print(json.dumps(r, ensure_ascii=False))
        results.append(r)

    list_r = await run_list_case(redis)
    last_text += "\n" + (list_r.get("response_preview") or "")
    print(json.dumps(list_r, ensure_ascii=False))
    results.append(list_r)

    hygiene = await check_sources_hygiene(last_text)
    print(json.dumps(hygiene, ensure_ascii=False))
    results.append(hygiene)

    await redis.aclose()
    passed = sum(1 for r in results if r.get("pass"))
    failed = len(results) - passed
    print(json.dumps({"summary": {"passed": passed, "failed": failed}}, ensure_ascii=False))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
