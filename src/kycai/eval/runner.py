"""Phase 6A eval runner — runs the golden dataset through the live
``handle_tooled_conversation`` agent loop and scores each response.

Emits a JSON report + Prometheus counters. Exit 0 = overall accuracy
>= min_accuracy threshold (default 0.85). Non-zero = regression.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from typing import Any

from redis.asyncio import from_url as redis_from_url

from kycai.agents import tool_executor as te
from kycai.agents.agent_loop import handle_tooled_conversation
from kycai.eval import adapters
from kycai.eval.dataset import EvalCase, all_cases
from kycai.eval.scorer import (
    ScoreResult,
    score_crypto,
    score_fact,
    score_list,
    score_static,
    score_weather,
)


@dataclass
class CaseReport:
    id: str
    category: str
    query: str
    passed: bool
    reason: str
    extracted: Any
    ground: Any
    latency_s: float
    # Phase 6A + INT-2: "skipped" means the external ground-truth API
    # (CoinGecko, Open-Meteo, Wikipedia) did not return a reference value
    # — the case is excluded from both numerator and denominator in
    # accuracy so transient upstream flakes don't skew the signal.
    skipped: bool = False


# ── fetch ground truth per case ──────────────────────────────────────────────


async def _ground_truth(case: EvalCase) -> Any:
    if case.category == "crypto":
        return await adapters.fetch_coingecko_usd(case.ground_truth)
    if case.category == "weather":
        lat, lon = case.ground_truth
        return await adapters.fetch_open_meteo_c(lat, lon)
    if case.category == "static":
        return await adapters.fetch_wikipedia_extract(case.ground_truth)
    # fact / list — ground already baked into the case.
    return case.ground_truth


# ── tool_executor override for list cases (mocked source) ───────────────────


def _list_mocks(case: EvalCase) -> dict[str, Any]:
    items = case.ground_truth
    title = case.query
    bullet_list = "\n".join(f"{i}. {it}" for i, it in enumerate(items, 1))

    async def fake_search(args, *, user_id, redis):
        return {
            "query": args.get("query", ""),
            "results": [
                {
                    "title": title,
                    "url": "https://example.com/mocked-list",
                    "snippet": "; ".join(items),
                    "engine": "searxng:mock",
                }
            ],
        }

    async def fake_fetch(args, *, user_id, redis):
        return {
            "url": args.get("url", ""),
            "content": f"# {title}\n\n{bullet_list}\n",
        }

    return {"web_search": fake_search, "web_fetch": fake_fetch}


# ── score dispatch ──────────────────────────────────────────────────────────


def _score(case: EvalCase, response: str, ground: Any) -> ScoreResult:
    if case.category == "crypto":
        return score_crypto(response, ground, case.tolerance or 0.05)
    if case.category == "weather":
        return score_weather(response, ground, case.tolerance or 3.0)
    if case.category == "fact":
        return score_fact(response, case.ground_truth)
    if case.category == "static":
        return score_static(response, ground)
    if case.category == "list":
        return score_list(response, case.ground_truth)
    raise ValueError(f"unknown category: {case.category}")


# ── single-case runner ──────────────────────────────────────────────────────


async def run_one(case: EvalCase, redis) -> CaseReport:
    ground = await _ground_truth(case)

    # Phase 6A + INT-2 — categories that rely on a live external API for
    # ground truth mark the case "skipped" if the API didn't respond. A
    # skipped case does not count toward pass rate (excluded from both
    # numerator and denominator).
    _external_gt = {"crypto", "weather", "static"}
    if case.category in _external_gt and ground is None:
        return CaseReport(
            id=case.id,
            category=case.category,
            query=case.query,
            passed=False,
            reason="ground_truth_unavailable",
            extracted=None,
            ground=None,
            latency_s=0.0,
            skipped=True,
        )

    executors_orig = dict(te.TOOL_EXECUTORS)
    if case.category == "list":
        te.TOOL_EXECUTORS.update(_list_mocks(case))

    start = time.monotonic()
    try:
        from kycai.agents.router_heuristic import assess_search_need

        force = assess_search_need(case.query).signal == "strong_yes"
        response = await handle_tooled_conversation(
            f"eval-{case.id}",
            case.query,
            role="reasoning",
            redis=redis,
            force_tool_use=force,
        )
    except Exception as exc:
        response = ""
        score = ScoreResult(False, None, ground, f"agent_loop_raised: {type(exc).__name__}")
        elapsed = time.monotonic() - start
    else:
        elapsed = time.monotonic() - start
        score = _score(case, response, ground)
    finally:
        te.TOOL_EXECUTORS.clear()
        te.TOOL_EXECUTORS.update(executors_orig)

    return CaseReport(
        id=case.id,
        category=case.category,
        query=case.query,
        passed=score.passed,
        reason=score.reason,
        extracted=score.extracted,
        ground=score.ground,
        latency_s=round(elapsed, 2),
        skipped=False,
    )


# ── full batch + report ─────────────────────────────────────────────────────


async def run_all(min_accuracy: float = 0.85) -> tuple[int, dict[str, Any]]:
    """Returns (exit_code, report_dict)."""
    redis_url = os.environ.get("REDIS_URL", "redis://kyc-redis:6379/0")
    redis = await redis_from_url(redis_url, encoding="utf-8", decode_responses=True)

    # 2026-04-27 — eval budget guard. Refuse to run if we've already
    # blown through the monthly cap. ``precheck`` reads cloud_call_log
    # via a fresh session_factory (this process has no FastAPI
    # ``app.state``). Any failure here is logged but does NOT block
    # eval — fail-open so a transient DB hiccup can't strand the
    # daily eval. ``write_daily_summary`` runs at the end regardless
    # and will flag overruns.
    try:
        from kycai.db.session import build_engine, build_session_factory
        from kycai.eval.budget import EvalBudgetExceeded, precheck

        _budget_engine = build_engine()
        _budget_sf = build_session_factory(_budget_engine)
    except Exception as exc:  # noqa: BLE001
        print(
            json.dumps({"budget_setup_skipped": str(exc)}, ensure_ascii=False),
            file=sys.stderr,
        )
        _budget_sf = None
    else:
        try:
            await precheck(_budget_sf)
        except EvalBudgetExceeded as exc:
            print(
                json.dumps(
                    {"budget_exceeded": str(exc), "scope": exc.scope,
                     "current_usd": str(exc.current),
                     "limit_usd": str(exc.limit)},
                    ensure_ascii=False,
                ),
                file=sys.stderr,
            )
            return 2, {"refused": True, "reason": str(exc)}

    try:
        cases = all_cases()
        reports: list[CaseReport] = []
        for case in cases:
            r = await run_one(case, redis)
            reports.append(r)
            # Emit per-case line so partial progress is visible in logs.
            print(json.dumps(asdict(r), ensure_ascii=False))

        # INT-2: skipped cases (external ground truth unavailable) are
        # excluded from both sides of the accuracy fraction.
        passed = sum(1 for r in reports if r.passed and not r.skipped)
        skipped = sum(1 for r in reports if r.skipped)
        scored_total = len(reports) - skipped
        accuracy = passed / scored_total if scored_total else 0.0
        cat_pass: dict[str, int] = defaultdict(int)
        cat_total: Counter[str] = Counter()
        cat_skipped: Counter[str] = Counter()
        for r in reports:
            if r.skipped:
                cat_skipped[r.category] += 1
                continue
            cat_total[r.category] += 1
            if r.passed:
                cat_pass[r.category] += 1

        # Emit Prometheus counters + histogram via the usual module so
        # the metrics server on :9108 exposes them.
        try:
            from kycai.eval import metrics as evmx

            evmx.set_last_run_timestamp(int(time.time()))
            for cat, tot in cat_total.items():
                p = cat_pass.get(cat, 0)
                evmx.set_accuracy(cat, p / tot if tot else 0.0)
                evmx.inc_failed(cat, tot - p)
            for cat, n in cat_skipped.items():
                evmx.inc_skipped(cat, n)
            evmx.push_snapshot()
        except Exception as exc:
            print(
                json.dumps({"metrics_push_error": str(exc)}, ensure_ascii=False),
                file=sys.stderr,
            )

        summary = {
            "total": len(reports),
            "scored_total": scored_total,
            "passed": passed,
            "failed": scored_total - passed,
            "skipped": skipped,
            "accuracy": round(accuracy, 4),
            "min_accuracy": min_accuracy,
            "per_category": {
                cat: {
                    "passed": cat_pass.get(cat, 0),
                    "total": cat_total[cat],
                    "skipped": cat_skipped.get(cat, 0),
                }
                for cat in set(cat_total) | set(cat_skipped)
            },
        }
        report = {"summary": summary, "cases": [asdict(r) for r in reports]}
        print(json.dumps({"summary": summary}, ensure_ascii=False))

        # 2026-04-27 — daily summary log line. Always emitted on
        # successful runs so operators can audit cost growth. Skipped
        # silently if the budget session_factory wasn't built (e.g.
        # DB unreachable at startup) — eval already ran, the line is
        # just observability.
        if _budget_sf is not None:
            try:
                from kycai.eval.budget import write_daily_summary

                await write_daily_summary(_budget_sf)
            except Exception as exc:  # noqa: BLE001
                print(
                    json.dumps(
                        {"budget_summary_failed": str(exc)},
                        ensure_ascii=False,
                    ),
                    file=sys.stderr,
                )

        return (0 if accuracy >= min_accuracy else 1, report)
    finally:
        await redis.aclose()
        if _budget_sf is not None:
            try:
                await _budget_engine.dispose()
            except Exception:  # noqa: BLE001
                pass


def main() -> int:
    exit_code, report = asyncio.run(run_all())
    # Persist to /var/log/kycai/eval if the dir exists (cron scenario).
    out_dir = os.environ.get("EVAL_REPORT_DIR", "/var/log/kycai/eval")
    try:
        os.makedirs(out_dir, exist_ok=True)
        path = os.path.join(out_dir, f"{int(time.time())}.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=2)
        print(f"report written to {path}")
    except OSError as exc:
        print(f"could not write report: {exc}", file=sys.stderr)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
