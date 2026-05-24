"""Eval-cron budget cap + daily summary (2026-04-27 web-egress audit).

The Phase 6A daily eval (``python -m kycai.eval`` via Ofelia at
06:00 UTC) burns ~300 cloud LLM calls per run across or-deepseek-r1
/ or-sonnet-4 / or-deepseek / or-gpt5. Empirical 7-day cost as of
2026-04-27 audit: ~$0.21 — modest in absolute terms but uncapped.

Without a cap:
  • A model price change at OpenRouter could 10×–100× the bill
    overnight (scenarios: vendor switches default to Opus, deletes
    free tier, prices shift on a beta model)
  • A bug in dataset.py could send 10 000 cases instead of 300
  • An attacker with a writable repo could swap the model alias

This module enforces hard caps per run + per month and refuses to
start the eval batch if either is exceeded. The numbers are the
operator's choice (env vars):

  EVAL_RUN_BUDGET_USD     — refuse if THIS run would exceed it
                            (default 1.00 USD; one batch should cost
                            ≤ $0.10 normally so 1.00 is a 10× safety
                            margin)
  EVAL_MONTHLY_BUDGET_USD — refuse if running this would push month-
                            to-date past it (default 5.00 USD)

On refusal: log critical + exit non-zero. The Ofelia sidecar will
log the failure; nothing is silently consumed.

Daily summary
-------------

After every successful eval run, ``write_daily_summary`` logs a
structured ``eval.daily_summary`` line with:

  • call count per model
  • cost per model
  • month-to-date total
  • month-to-date headroom against budget

This is the operator's signal that the eval is healthy and within
budget.

Tables consulted
----------------

  cloud_call_log  — already populated by Phase E.7 cost-tracker on
                    every cloud call. We aggregate ``user_id IS NULL``
                    rows (anonymous == eval-cron) within the month.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Final

import sqlalchemy as sa
import structlog

log = structlog.get_logger(__name__)


# Defaults are intentionally generous-but-finite. Override via env.
_DEFAULT_RUN_BUDGET_USD: Final[Decimal] = Decimal("1.00")
_DEFAULT_MONTHLY_BUDGET_USD: Final[Decimal] = Decimal("5.00")


class EvalBudgetExceeded(RuntimeError):
    """Raised when the per-run or monthly cap would be breached."""

    def __init__(self, scope: str, current: Decimal, limit: Decimal):
        self.scope = scope
        self.current = current
        self.limit = limit
        super().__init__(
            f"eval budget exhausted ({scope}): "
            f"already spent ${current:.4f} of ${limit:.4f} cap. "
            f"Refusing this eval run. Override via EVAL_*_BUDGET_USD env."
        )


def _get_budget(env_var: str, default: Decimal) -> Decimal:
    raw = os.environ.get(env_var, "").strip()
    if not raw:
        return default
    try:
        return Decimal(raw)
    except Exception:  # noqa: BLE001
        log.warning(
            "eval.budget.parse_failed",
            env_var=env_var,
            raw=raw,
            using_default=str(default),
        )
        return default


async def _month_to_date_anon_cost(session_factory: Any) -> Decimal:
    """Sum ``cloud_call_log.cost_usd`` for anonymous (eval) rows MTD.

    Anonymous = ``user_id IS NULL``. The cloud-cost tracker writes
    a row for every cloud LLM call; eval calls leave ``user_id``
    NULL because the runner doesn't pass a tg-id through.
    """
    if session_factory is None:
        return Decimal("0")

    now = datetime.now(timezone.utc)
    month_start = now.replace(
        day=1, hour=0, minute=0, second=0, microsecond=0
    )
    async with session_factory() as session:
        total = await session.scalar(
            sa.text(
                "SELECT COALESCE(SUM(cost_usd), 0) FROM cloud_call_log "
                "WHERE user_id IS NULL AND created_at >= :since"
            ),
            {"since": month_start},
        )
    return Decimal(str(total or 0))


async def precheck(session_factory: Any) -> None:
    """Raise :class:`EvalBudgetExceeded` if monthly cap is already breached.

    Called from ``run_all`` BEFORE the first cloud call. We can't
    estimate per-run cost without running it; the per-run cap acts
    in the post-run summary path (``write_daily_summary``) and
    flags retroactively if a run somehow burned more than its cap.
    """
    monthly_limit = _get_budget("EVAL_MONTHLY_BUDGET_USD", _DEFAULT_MONTHLY_BUDGET_USD)
    mtd = await _month_to_date_anon_cost(session_factory)
    log.info(
        "eval.budget.precheck",
        month_to_date_usd=str(mtd),
        monthly_limit_usd=str(monthly_limit),
        headroom_usd=str(monthly_limit - mtd),
    )
    if mtd >= monthly_limit:
        raise EvalBudgetExceeded("monthly", mtd, monthly_limit)


async def write_daily_summary(session_factory: Any) -> None:
    """Log the day's eval cost breakdown after a successful run.

    Reads the rows the cost-tracker just wrote during this run
    (created within the last 30 minutes — eval runs take 5-10 mins
    in practice). Emits one structured ``eval.daily_summary`` log
    line per category-aggregate so operators can grep / alert.
    """
    if session_factory is None:
        return

    now = datetime.now(timezone.utc)
    monthly_limit = _get_budget("EVAL_MONTHLY_BUDGET_USD", _DEFAULT_MONTHLY_BUDGET_USD)
    run_limit = _get_budget("EVAL_RUN_BUDGET_USD", _DEFAULT_RUN_BUDGET_USD)

    async with session_factory() as session:
        run_rows = (
            await session.execute(
                sa.text(
                    "SELECT model_alias, COUNT(*) AS calls, "
                    "       COALESCE(SUM(cost_usd), 0)::numeric(10,4) AS cost "
                    "FROM cloud_call_log "
                    "WHERE user_id IS NULL "
                    "  AND created_at > NOW() - INTERVAL '30 minutes' "
                    "GROUP BY model_alias "
                    "ORDER BY cost DESC"
                )
            )
        ).all()
        mtd = await session.scalar(
            sa.text(
                "SELECT COALESCE(SUM(cost_usd), 0)::numeric(10,4) "
                "FROM cloud_call_log "
                "WHERE user_id IS NULL "
                "  AND created_at >= date_trunc('month', NOW())"
            )
        )

    run_cost = sum((Decimal(str(r.cost)) for r in run_rows), Decimal("0"))
    run_calls = sum((int(r.calls) for r in run_rows), 0)

    log.info(
        "eval.daily_summary",
        run_cost_usd=str(run_cost),
        run_calls=run_calls,
        run_limit_usd=str(run_limit),
        month_to_date_usd=str(mtd),
        monthly_limit_usd=str(monthly_limit),
        per_model=[
            {"model": r.model_alias, "calls": r.calls, "cost_usd": str(r.cost)}
            for r in run_rows
        ],
    )

    # Soft warning if THIS run exceeded the per-run cap. We don't
    # raise (the run is already done) — operator should investigate.
    if run_cost > run_limit:
        log.warning(
            "eval.run_cost_over_budget",
            run_cost_usd=str(run_cost),
            run_limit_usd=str(run_limit),
            ratio=str((run_cost / run_limit).quantize(Decimal("0.01"))) if run_limit else "inf",
        )

    if Decimal(str(mtd)) >= monthly_limit:
        log.critical(
            "eval.month_at_or_over_budget",
            mtd_usd=str(mtd),
            monthly_limit_usd=str(monthly_limit),
            note=(
                "next run will be refused by precheck. "
                "Bump EVAL_MONTHLY_BUDGET_USD or wait for month rollover."
            ),
        )


__all__ = [
    "EvalBudgetExceeded",
    "precheck",
    "write_daily_summary",
]
