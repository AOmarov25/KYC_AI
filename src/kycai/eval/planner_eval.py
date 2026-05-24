"""Planner sub-agent quality eval harness (Phase C.0 Task 5.5).

Runs 20 synthetic queries through the planner and scores each on
deterministic structural properties (plan length, synthesis step,
valid tool references, complexity bracketing, etc.). The pass rate
becomes both a quality gate for activation and a regression guard
whenever the planner prompt or code changes.

Usage:
    # from inside the bot container:
    docker exec kyc-telegram-bot-1 python -m kycai.eval.planner_eval

    # or via the wrapper:
    bash /opt/kyc/scripts/run_planner_eval.sh

Concurrency: 3-way. vLLM batches under the hood; sequential would make
the feedback loop painful during prompt iteration.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Callable

# Side-effect: register the planner in SUBAGENT_REGISTRY.
import kycai.agents.subagents  # noqa: F401
from kycai.agents.subagent import run_subagent


CheckFn = Callable[[dict], "tuple[bool, str]"]


@dataclass
class EvalCase:
    query: str
    category: str  # "simple" | "research" | "vault" | "code" | "compare" | "edge"
    checks: list[CheckFn] = field(default_factory=list)


# ── check builders ────────────────────────────────────────────────────────


def check_plan_length(min_steps: int, max_steps: int) -> CheckFn:
    def _check(output: dict) -> tuple[bool, str]:
        plan = output.get("plan", [])
        if not isinstance(plan, list):
            return False, f"plan is {type(plan).__name__}, expected list"
        n = len(plan)
        if not (min_steps <= n <= max_steps):
            return False, f"plan length {n} outside [{min_steps}, {max_steps}]"
        return True, ""

    _check.__name__ = f"plan_length[{min_steps},{max_steps}]"
    return _check


def check_has_synthesis_final_step() -> CheckFn:
    def _check(output: dict) -> tuple[bool, str]:
        plan = output.get("plan", [])
        if not plan:
            return False, "empty plan"
        final = plan[-1]
        if not isinstance(final, dict):
            return False, "final step not object"
        if final.get("tool") is not None:
            return False, f"final step has tool={final.get('tool')}, expected null"
        return True, ""

    _check.__name__ = "has_synthesis_final_step"
    return _check


def check_has_research_step(required_tools: list[str] | None = None) -> CheckFn:
    required = required_tools or ["web_search", "web_fetch", "vault_search"]

    def _check(output: dict) -> tuple[bool, str]:
        plan = output.get("plan", [])
        tools_used = {s.get("tool") for s in plan if isinstance(s, dict) and s.get("tool")}
        if not any(t in tools_used for t in required):
            return False, f"no research tool used; tools={sorted(tools_used)}"
        return True, ""

    _check.__name__ = f"has_research_step[{','.join(required)}]"
    return _check


def check_complexity_in_range(allowed: list[str]) -> CheckFn:
    def _check(output: dict) -> tuple[bool, str]:
        c = output.get("complexity", "")
        if c not in allowed:
            return False, f"complexity '{c}' not in {allowed}"
        return True, ""

    _check.__name__ = f"complexity_in[{','.join(allowed)}]"
    return _check


_VALID_TOOLS = {
    "web_search",
    "web_fetch",
    "weather_fetch",
    "vault_search",
    "vault_get_note",
    "vault_list_notes",
    "vault_create_note",
    "vault_update_note",
    "vault_append_note",
    "vault_delete_note",
    "vault_list_backlinks",
    "vault_move_note",
    "vault_get_revisions",
    "vault_rollback_note",
    "spawn_subagent",
}


def check_valid_tool_names() -> CheckFn:
    def _check(output: dict) -> tuple[bool, str]:
        plan = output.get("plan", [])
        for i, step in enumerate(plan):
            if not isinstance(step, dict):
                return False, f"step {i} not object"
            tool = step.get("tool")
            if tool is not None and tool not in _VALID_TOOLS:
                return False, f"step {i} references unknown tool '{tool}'"
        return True, ""

    _check.__name__ = "valid_tool_names"
    return _check


def check_is_dict_output() -> CheckFn:
    def _check(output: dict) -> tuple[bool, str]:
        if not isinstance(output, dict):
            return False, f"output is {type(output).__name__}, expected dict"
        return True, ""

    _check.__name__ = "is_dict_output"
    return _check


# ── 20-case eval dataset ──────────────────────────────────────────────────

EVAL_CASES: list[EvalCase] = [
    # Simple factual — short plans
    EvalCase(
        query="Какая погода в Москве?",
        category="simple",
        checks=[
            check_plan_length(2, 4),
            check_has_synthesis_final_step(),
            check_complexity_in_range(["simple", "medium"]),
            check_valid_tool_names(),
        ],
    ),
    EvalCase(
        query="What's 2+2?",
        category="simple",
        checks=[
            check_plan_length(1, 3),
            check_complexity_in_range(["simple"]),
            check_valid_tool_names(),
        ],
    ),
    # Research — must call a web tool
    EvalCase(
        query="Compare Python vs Go for backend microservices performance",
        category="research",
        checks=[
            check_plan_length(3, 6),
            check_has_synthesis_final_step(),
            check_has_research_step(["web_search"]),
            check_complexity_in_range(["medium", "complex"]),
            check_valid_tool_names(),
        ],
    ),
    EvalCase(
        query="Latest NVIDIA GPU releases 2026",
        category="research",
        checks=[
            check_plan_length(2, 5),
            check_has_research_step(["web_search", "web_fetch"]),
            check_valid_tool_names(),
        ],
    ),
    # Vault queries
    EvalCase(
        query="Find my notes about investing strategies",
        category="vault",
        checks=[
            check_plan_length(2, 5),
            check_has_research_step(["vault_search", "vault_list_notes"]),
            check_has_synthesis_final_step(),
            check_valid_tool_names(),
        ],
    ),
    EvalCase(
        query="Summarize what I wrote about product management",
        category="vault",
        checks=[
            check_plan_length(2, 5),
            check_has_research_step(["vault_search"]),
            check_valid_tool_names(),
        ],
    ),
    # Compare / hybrid
    EvalCase(
        query="Сравни микросервисы и монолит, найди мои заметки по теме, напиши вывод",
        category="compare",
        checks=[
            check_plan_length(3, 7),
            check_has_synthesis_final_step(),
            check_complexity_in_range(["medium", "complex"]),
            check_valid_tool_names(),
        ],
    ),
    EvalCase(
        query="Research top 3 VC firms investing in AI 2026, check my notes for past mentions",
        category="compare",
        checks=[
            check_plan_length(4, 8),
            check_has_research_step(["web_search"]),
            check_complexity_in_range(["medium", "complex"]),
            check_valid_tool_names(),
        ],
    ),
    # Edge: empty query — whatever the model returns, don't crash
    EvalCase(
        query="",
        category="edge",
        checks=[check_is_dict_output()],
    ),
    # Tell-me-about (concept)
    EvalCase(
        query="Tell me about transformer architecture",
        category="simple",
        checks=[
            check_plan_length(2, 5),
            check_valid_tool_names(),
            check_has_synthesis_final_step(),
        ],
    ),
    # Multilingual: Spanish weather
    EvalCase(
        query="¿Cuál es la capital de Francia y qué tiempo hace ahí?",
        category="simple",
        checks=[
            check_plan_length(1, 4),
            check_valid_tool_names(),
        ],
    ),
    # Multilingual: Chinese weather
    EvalCase(
        query="东京现在天气怎么样?",
        category="simple",
        checks=[
            check_plan_length(1, 3),
            check_valid_tool_names(),
        ],
    ),
    # Code
    EvalCase(
        query="Debug this Python snippet: def f(x): return x**2",
        category="code",
        checks=[
            check_plan_length(1, 4),
            check_has_synthesis_final_step(),
            check_valid_tool_names(),
        ],
    ),
    EvalCase(
        query="Write a React component for a login form",
        category="code",
        checks=[
            check_plan_length(1, 4),
            check_has_synthesis_final_step(),
            check_valid_tool_names(),
        ],
    ),
    # Ambiguous
    EvalCase(
        query="Tell me something interesting",
        category="edge",
        checks=[
            check_plan_length(1, 3),
            check_valid_tool_names(),
        ],
    ),
    # Long research
    EvalCase(
        query=(
            "Deep dive: impact of quantum computing on RSA encryption, "
            "current timeline, mitigation strategies"
        ),
        category="research",
        checks=[
            check_plan_length(3, 8),
            check_has_research_step(["web_search"]),
            check_complexity_in_range(["medium", "complex"]),
            check_valid_tool_names(),
        ],
    ),
    # Current events
    EvalCase(
        query="What happened in tech news today?",
        category="research",
        checks=[
            check_plan_length(2, 5),
            check_has_research_step(["web_search"]),
            check_valid_tool_names(),
        ],
    ),
    # Personal + research
    EvalCase(
        query="Based on my notes about Python, what frameworks should I learn next?",
        category="vault",
        checks=[
            check_plan_length(3, 6),
            check_has_research_step(["vault_search"]),
            check_has_synthesis_final_step(),
            check_valid_tool_names(),
        ],
    ),
    # Math / reasoning
    EvalCase(
        query="Prove that √2 is irrational",
        category="simple",
        checks=[
            check_plan_length(1, 3),
            check_complexity_in_range(["medium", "complex"]),
            check_valid_tool_names(),
        ],
    ),
    # Vague technical
    EvalCase(
        query="How do I make my app faster?",
        category="edge",
        checks=[
            check_plan_length(1, 5),
            check_valid_tool_names(),
        ],
    ),
]


# ── runner ────────────────────────────────────────────────────────────────


async def _eval_one(
    idx: int,
    case: EvalCase,
    sem: asyncio.Semaphore,
) -> dict[str, Any]:
    async with sem:
        try:
            result = await run_subagent("planner", case.query)
        except Exception as exc:  # noqa: BLE001 — surface as failure, never bubble
            return {
                "idx": idx,
                "category": case.category,
                "query": case.query[:80],
                "passed": False,
                "reason": f"exception: {exc}",
                "output": None,
                "subagent_success": False,
                "iterations_used": 0,
                "latency_ms": 0,
                "tokens_in": 0,
                "tokens_out": 0,
            }

        if not result.success:
            return {
                "idx": idx,
                "category": case.category,
                "query": case.query[:80],
                "passed": False,
                "reason": f"subagent_failed: {result.error}",
                "output": None,
                "subagent_success": False,
                "iterations_used": result.iterations_used,
                "latency_ms": result.latency_ms,
                "tokens_in": result.tokens_in,
                "tokens_out": result.tokens_out,
            }

        failed_checks: list[str] = []
        for check_fn in case.checks:
            ok, reason = check_fn(result.output)
            if not ok:
                failed_checks.append(f"{check_fn.__name__}: {reason}")

        return {
            "idx": idx,
            "category": case.category,
            "query": case.query[:80],
            "passed": not failed_checks,
            "reason": "; ".join(failed_checks) if failed_checks else "",
            "output": result.output,
            "subagent_success": True,
            "iterations_used": result.iterations_used,
            "latency_ms": result.latency_ms,
            "tokens_in": result.tokens_in,
            "tokens_out": result.tokens_out,
        }


async def run_eval(*, concurrency: int = 3) -> dict[str, Any]:
    """Run all eval cases, return structured results."""
    sem = asyncio.Semaphore(concurrency)
    start = time.monotonic()

    tasks = [_eval_one(i, case, sem) for i, case in enumerate(EVAL_CASES)]
    per_case = await asyncio.gather(*tasks)

    total_latency = time.monotonic() - start

    passed = sum(1 for r in per_case if r["passed"])
    failed = len(per_case) - passed

    by_cat: dict[str, dict[str, int]] = {}
    for r in per_case:
        c = r["category"]
        slot = by_cat.setdefault(c, {"total": 0, "passed": 0})
        slot["total"] += 1
        if r["passed"]:
            slot["passed"] += 1

    total_tokens_in = sum(r["tokens_in"] for r in per_case)
    total_tokens_out = sum(r["tokens_out"] for r in per_case)

    return {
        "total": len(per_case),
        "passed": passed,
        "failed": failed,
        "pass_rate": passed / len(per_case) if per_case else 0.0,
        "wall_seconds": round(total_latency, 1),
        "tokens_in_total": total_tokens_in,
        "tokens_out_total": total_tokens_out,
        "by_category": by_cat,
        "failures": [
            {
                "idx": r["idx"],
                "category": r["category"],
                "query": r["query"],
                "reason": r["reason"],
                "output_preview": (
                    str(r["output"])[:240] if r["output"] is not None else None
                ),
                "latency_ms": r["latency_ms"],
                "iterations_used": r["iterations_used"],
            }
            for r in per_case
            if not r["passed"]
        ],
        "per_case": per_case,
    }


def _summary(results: dict[str, Any]) -> str:
    lines = [
        f"Pass rate: {results['pass_rate']*100:.0f}% "
        f"({results['passed']}/{results['total']})",
        f"Wall: {results['wall_seconds']}s  "
        f"Tokens in/out: {results['tokens_in_total']} / {results['tokens_out_total']}",
        "By category:",
    ]
    for cat, stats in sorted(results["by_category"].items()):
        lines.append(f"  {cat:<10} {stats['passed']}/{stats['total']}")
    if results["failures"]:
        lines.append("Failures:")
        for f in results["failures"]:
            lines.append(
                f"  [{f['idx']:>2}] {f['category']:<8} "
                f"'{f['query']}' — {f['reason']}"
            )
    return "\n".join(lines)


def main() -> int:
    results = asyncio.run(run_eval())
    print(json.dumps(results, indent=2, ensure_ascii=False, default=str))
    print("\n" + "=" * 70)
    print(_summary(results))
    # Exit non-zero when below 70% so CI / operator scripts can gate on it.
    return 0 if results["pass_rate"] >= 0.70 else 2


if __name__ == "__main__":
    sys.exit(main())
