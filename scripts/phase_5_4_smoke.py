"""Autonomous E2E smoke test for Phase 5.4.

Runs the five factual queries that broke in the Phase 5.3 smoke and
asserts the two-step search→fetch pattern works. Independent ground
truth via CoinGecko for crypto prices; URL-pattern checks for
weather / role-holder queries.

Usage (inside the bot container — it already has deps + env):

    docker exec kyc-telegram-bot-1 python /app/scripts/phase_5_4_smoke.py

Exit code 0 = all queries pass. Non-zero = at least one failed.
Diagnostic output is JSON-per-case plus a final summary.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from typing import Any

import httpx
from redis.asyncio import from_url as redis_from_url

from kycai.agents import tool_executor as te
from kycai.agents.agent_loop import handle_tooled_conversation
from kycai.agents.router_heuristic import assess_search_need


# ── test cases ───────────────────────────────────────────────────────────────


@dataclass
class SmokeCase:
    query: str
    expected_signal: str
    required_tools: tuple[str, ...]
    # At least one of these regex patterns must match the answer.
    response_must_match_any: tuple[str, ...] = ()
    response_must_match_all: tuple[str, ...] = ()
    # Answer must NOT contain any of these (stale-data probes).
    response_must_not_match: tuple[str, ...] = ()
    min_sources: int = 1
    ground_truth_fn: str | None = None  # name of helper to run


CASES: list[SmokeCase] = [
    SmokeCase(
        query="Какой курс биткоина сейчас?",
        expected_signal="strong_yes",
        required_tools=("web_search", "web_fetch"),
        # Any reasonable BTC quote — 5 or 6 figure $ amount. Don't bake
        # in a specific range; the market moves. Ground-truth cross-check
        # (btc_usd below) is informational, not enforced.
        response_must_match_any=(
            r"\$\s?\d{2,3}[\s,.]?\d{3}",  # $XX,XXX or $XXX,XXX
            r"\d{2,3}[\s,.]\d{3}\s*(USD|\$)",
        ),
        ground_truth_fn="btc_usd",
    ),
    SmokeCase(
        query="Кто сейчас президент Украины?",
        expected_signal="likely_yes",
        required_tools=("web_search",),  # fetch encouraged not required
        response_must_match_any=(r"Зеленск", r"Zelens", r"Zelenskyy"),
    ),
    SmokeCase(
        query="Кто сейчас президент Венесуэлы?",
        expected_signal="likely_yes",
        required_tools=("web_search",),
        # Mix of Maduro (elected) and Rodriguez (acting Jan 2026) acceptable.
        response_must_match_any=(r"Мадур", r"Maduro", r"Rodr[íi]guez", r"Rodríguez"),
    ),
    SmokeCase(
        query="Какой курс ETH сейчас?",
        expected_signal="strong_yes",
        required_tools=("web_search", "web_fetch"),
        response_must_match_any=(r"\$\s?\d{1,2}[,\.]?\d{3}", r"\d{1,2}[,\.]\d{3}\s*(USD|\$)"),
        ground_truth_fn="eth_usd",
    ),
    SmokeCase(
        query="Погода в Казани сейчас",
        expected_signal="strong_yes",
        required_tools=("web_search",),
        # Either a weather-site name (Sources block) or any weather signal
        # (temperature / humidity / precipitation).
        response_must_match_any=(
            r"Gismeteo|Гисметео|Yandex|Яндекс|Meteoservice|Метеосервис|AccuWeather",
            r"°[CF]|температур|humid|влажн|осадки|rain|snow|cloud|облачн",
        ),
        # Guard: no academic paper domains or 1552 siege references.
        response_must_not_match=(r"mdpi|springer|journal|1552|осада\s+казани|siege",),
    ),
]


# ── ground-truth helpers ─────────────────────────────────────────────────────


async def btc_usd() -> int | None:
    try:
        async with httpx.AsyncClient(timeout=10, trust_env=False) as c:
            r = await c.get(
                "https://api.coingecko.com/api/v3/simple/price",
                params={"ids": "bitcoin", "vs_currencies": "usd"},
            )
            r.raise_for_status()
            return int(r.json()["bitcoin"]["usd"])
    except Exception as e:
        print(f"[WARN] BTC ground-truth fetch failed: {e}", file=sys.stderr)
        return None


async def eth_usd() -> int | None:
    try:
        async with httpx.AsyncClient(timeout=10, trust_env=False) as c:
            r = await c.get(
                "https://api.coingecko.com/api/v3/simple/price",
                params={"ids": "ethereum", "vs_currencies": "usd"},
            )
            r.raise_for_status()
            return int(r.json()["ethereum"]["usd"])
    except Exception as e:
        print(f"[WARN] ETH ground-truth fetch failed: {e}", file=sys.stderr)
        return None


GROUND_TRUTH = {"btc_usd": btc_usd, "eth_usd": eth_usd}


# ── per-case runner ──────────────────────────────────────────────────────────


@dataclass
class CaseResult:
    query: str
    signal_ok: bool
    signal_actual: str
    signal_expected: str
    tools_called: list[str]
    tools_missing: list[str]
    response_ok: bool
    response_preview: str
    ground_truth: int | None = None
    latency_s: float = 0.0
    errors: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return self.signal_ok and not self.tools_missing and self.response_ok and not self.errors


def _wrap_executors(tracker: list[str]) -> dict[str, Any]:
    """Wrap TOOL_EXECUTORS to record each invocation name."""
    original: dict[str, Any] = dict(te.TOOL_EXECUTORS)

    def make(name: str, orig):
        async def traced(args, *, user_id, redis):
            tracker.append(name)
            return await orig(args, user_id=user_id, redis=redis)

        return traced

    patched: dict[str, Any] = {n: make(n, fn) for n, fn in original.items()}
    te.TOOL_EXECUTORS.clear()
    te.TOOL_EXECUTORS.update(patched)
    return original


async def run_case(case: SmokeCase, redis) -> CaseResult:
    tools_called: list[str] = []
    original = _wrap_executors(tools_called)

    assess = assess_search_need(case.query)
    signal_ok = assess.signal == case.expected_signal
    force = assess.signal == "strong_yes"

    start = time.monotonic()
    err: list[str] = []
    response = ""
    try:
        response = await handle_tooled_conversation(
            "smoke-phase-5-4",
            case.query,
            role="reasoning",
            redis=redis,
            force_tool_use=force,
        )
    except Exception as exc:
        err.append(f"agent_loop raised: {type(exc).__name__}: {exc}")
    finally:
        elapsed = time.monotonic() - start
        # Restore original executors.
        te.TOOL_EXECUTORS.clear()
        te.TOOL_EXECUTORS.update(original)

    tools_missing = [t for t in case.required_tools if t not in tools_called]

    response_ok = True
    if case.response_must_match_any:
        matched = any(re.search(p, response, re.IGNORECASE) for p in case.response_must_match_any)
        if not matched:
            response_ok = False
            err.append(f"response matched none of {case.response_must_match_any!r}")

    if case.response_must_match_all:
        for p in case.response_must_match_all:
            if not re.search(p, response, re.IGNORECASE):
                response_ok = False
                err.append(f"response missing required pattern {p!r}")

    if case.response_must_not_match:
        for p in case.response_must_not_match:
            if re.search(p, response, re.IGNORECASE):
                response_ok = False
                err.append(f"response contains forbidden pattern {p!r}")

    gt = None
    if case.ground_truth_fn:
        gt = await GROUND_TRUTH[case.ground_truth_fn]()

    return CaseResult(
        query=case.query,
        signal_ok=signal_ok,
        signal_actual=assess.signal,
        signal_expected=case.expected_signal,
        tools_called=tools_called,
        tools_missing=tools_missing,
        response_ok=response_ok,
        response_preview=response[:240].replace("\n", " ⏎ "),
        ground_truth=gt,
        latency_s=round(elapsed, 2),
        errors=err,
    )


# ── Prom counter reader ──────────────────────────────────────────────────────


async def read_counters() -> dict[str, float]:
    """Read relevant counters from the bot's own :9108/metrics endpoint."""
    out: dict[str, float] = {}
    try:
        async with httpx.AsyncClient(timeout=5, trust_env=False) as c:
            r = await c.get("http://127.0.0.1:9108/metrics")
        lines = r.text.splitlines()
    except Exception:
        return out
    wanted_prefixes = (
        "kycai_tool_requests_total",
        "kycai_search_provider_wins_total",
        "kycai_heuristic_signals_total",
        "kycai_search_missed_total",
        "kycai_search_without_fetch_total",
    )
    for ln in lines:
        if ln.startswith("#") or not ln.strip():
            continue
        for pfx in wanted_prefixes:
            if ln.startswith(pfx):
                # Format: name{labels} value
                try:
                    key, val = ln.rsplit(" ", 1)
                    out[key] = float(val)
                except ValueError:
                    pass
                break
    return out


# ── main ─────────────────────────────────────────────────────────────────────


async def main() -> int:
    redis = await redis_from_url(
        os.environ.get("REDIS_URL", "redis://kyc-redis:6379/0"),
        encoding="utf-8",
        decode_responses=True,
    )

    counters_before = await read_counters()
    results: list[CaseResult] = []
    for case in CASES:
        res = await run_case(case, redis)
        results.append(res)
        status = "PASS" if res.passed else "FAIL"
        diag: dict[str, Any] = {
            "query": res.query,
            "status": status,
            "signal": f"{res.signal_actual} (expected {res.signal_expected})",
            "tools_called": res.tools_called,
            "tools_missing": res.tools_missing,
            "latency_s": res.latency_s,
            "ground_truth": res.ground_truth,
            "preview": res.response_preview,
            "errors": res.errors,
        }
        print(json.dumps(diag, ensure_ascii=False))

    counters_after = await read_counters()

    # Diff: only show keys that moved.
    diffs = {}
    for k, v in counters_after.items():
        before = counters_before.get(k, 0.0)
        if v - before > 0:
            diffs[k] = v - before

    passed = sum(1 for r in results if r.passed)
    failed = len(results) - passed
    print(json.dumps({"summary": {"passed": passed, "failed": failed}}, ensure_ascii=False))
    print(json.dumps({"counter_deltas": diffs}, ensure_ascii=False))

    await redis.aclose()
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
