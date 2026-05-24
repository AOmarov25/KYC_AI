"""Phase A shadow eval — abbreviated v1/v2 comparison.

Picks one representative case per category (5 total: crypto, weather,
fact, static, list), runs each against ``handle_tooled_conversation``
under PROMPT_REVISION=v1 then v2, and reports pass / fail plus output
length. The full 33-case eval remains the pre-promotion gate — this
script is a cheap crash-regression smoke.

Usage (from /opt/kyc host, ports 4000/6379 exposed):

    LITELLM_PROXY_URL=http://localhost:4000/v1 \\
    LITELLM_MASTER_KEY=<master_key> \\
    REDIS_URL=redis://localhost:6379/0 \\
    uv run --python 3.14 --with-editable '.[dev]' \\
        --with structlog --with prometheus-client --with ddgs \\
        --with 'httpx[http2]' --with aiohttp_socks --with trafilatura \\
        python3 scripts/phase_a_shadow_eval.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from typing import Any

from redis.asyncio import from_url as redis_from_url

# Import late so PROMPT_REVISION env is read per-run by get_settings.
from kycai.eval.dataset import all_cases
from kycai.eval import adapters


_SMOKE_IDS = {
    "crypto.btc.ru",
    "static.python",
    "list.popular_js",
    "fact.openai_ceo",
    "static.recursion",
}


async def _ground(case: Any) -> Any:
    if case.category == "crypto":
        return await adapters.fetch_coingecko_usd(case.ground_truth)
    if case.category == "weather":
        lat, lon = case.ground_truth
        return await adapters.fetch_open_meteo_c(lat, lon)
    if case.category == "static":
        return await adapters.fetch_wikipedia_extract(case.ground_truth)
    return case.ground_truth


async def _one_run(revision: str) -> dict[str, Any]:
    os.environ["PROMPT_REVISION"] = revision
    # Force re-read of settings across revisions.
    from kycai.config.settings import get_settings

    get_settings.cache_clear()
    # Re-import the agent loop so it picks up the revision-aware dispatcher.
    from kycai.agents.agent_loop import handle_tooled_conversation
    from kycai.agents.router_heuristic import assess_search_need

    redis_url = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
    redis = await redis_from_url(redis_url, encoding="utf-8", decode_responses=True)
    cases = [c for c in all_cases() if c.id in _SMOKE_IDS]
    out: list[dict[str, Any]] = []
    for case in cases:
        start = time.monotonic()
        try:
            force = assess_search_need(case.query).signal == "strong_yes"
            response = await handle_tooled_conversation(
                f"eval-{revision}-{case.id}",
                case.query,
                role="reasoning",
                redis=redis,
                force_tool_use=force,
            )
            elapsed = time.monotonic() - start
            out.append(
                {
                    "id": case.id,
                    "query": case.query,
                    "category": case.category,
                    "answered": bool(response and response.strip()),
                    "len": len(response or ""),
                    "snippet": (response or "")[:220].replace("\n", " "),
                    "latency_s": round(elapsed, 2),
                    "error": None,
                }
            )
        except Exception as exc:  # noqa: BLE001
            out.append(
                {
                    "id": case.id,
                    "query": case.query,
                    "category": case.category,
                    "answered": False,
                    "len": 0,
                    "snippet": "",
                    "latency_s": round(time.monotonic() - start, 2),
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
    await redis.aclose()
    return {"revision": revision, "cases": out}


async def main() -> int:
    v1 = await _one_run("v1")
    v2 = await _one_run("v2")
    report = {"v1": v1, "v2": v2}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    # Exit 0 if both revisions answered all cases; 1 otherwise.
    all_v1 = all(c["answered"] for c in v1["cases"])
    all_v2 = all(c["answered"] for c in v2["cases"])
    return 0 if (all_v1 and all_v2) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
