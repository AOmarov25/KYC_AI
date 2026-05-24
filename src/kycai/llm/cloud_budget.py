"""Pre-call budget gate for cloud (OpenRouter) inference.

Companion to :mod:`kycai.llm.cloud_cost` — where the post-call writer
*records* spend, this module *decides* whether a call is allowed to
happen at all. The two together close out the Stage 5 prerequisites
from ``docs/ops/post-activation-plan.md``:

- **Post-call writer** (cloud_cost) — atomic daily/monthly reset +
  persist cost to ``user_cloud_budget`` + ``cloud_call_log``.
- **Pre-call gate** (this module) — read ``user_cloud_budget`` to
  compute remaining USD-for-today, return a decision the caller
  can honor (allow + remaining, or block + reason).

Called from :class:`AutoRouterHook` before cloud promotion: if the
scorer would pick an ``or-*`` model but the user has no daily budget
left, we fall back to the local alias and record a Prometheus
``cloud_budget_blocked_total`` counter.

Fail-mode: **closed**. DB unavailable → budget treated as zero →
cloud calls blocked. Inference still succeeds on the local fallback;
the user never sees an error, they just don't get upgraded to cloud.
That's safer for the "first hour of CLOUD_ROUTING_ENABLED=true" than
fail-open (which would mean a DB outage unlocks unlimited spend).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Optional

import structlog

log = structlog.get_logger(__name__)


# ── session_factory hand-off (shared shape with cloud_cost) ────────────────


_SESSION_FACTORY: Any = None
_LAZY_FACTORY: Any = None


def set_session_factory(factory: Any) -> None:
    """Register a session_factory so the gate doesn't need to build its
    own engine. Called from ``main.py`` startup alongside
    ``cloud_cost.set_session_factory``.
    """
    global _SESSION_FACTORY
    _SESSION_FACTORY = factory


def _get_factory() -> Any:
    """Return the first available session factory.

    Preference order:
      1. Factory registered via ``set_session_factory`` (FastAPI startup).
      2. Lazy factory built from settings.database_url (LiteLLM-proxy
         container has no FastAPI startup, so this is the path it uses).

    Returns ``None`` when both mechanisms fail, which the caller treats
    as "budget unknown → block cloud" per the fail-closed policy.
    """
    global _LAZY_FACTORY
    if _SESSION_FACTORY is not None:
        return _SESSION_FACTORY
    if _LAZY_FACTORY is None:
        try:
            from kycai.db.session import build_engine, build_session_factory

            engine = build_engine()
            _LAZY_FACTORY = build_session_factory(engine)
        except Exception as exc:  # noqa: BLE001
            log.warning("cloud_budget.lazy_engine_failed", error=str(exc))
            return None
    return _LAZY_FACTORY


# ── decision shape ─────────────────────────────────────────────────────────


@dataclass(frozen=True)
class BudgetDecision:
    """Outcome of a pre-call budget check.

    ``allowed`` — True iff a cloud call is permitted.
    ``remaining_usd`` — USD left for today; 0.0 when allowed=False.
    ``reason`` — short tag for metrics / logs. One of:
        ``ok``                   (allowed)
        ``daily_cap_zero``       (plan has no cloud allowance)
        ``daily_cap_exceeded``   (used_today ≥ daily_cap)
        ``monthly_cap_exceeded`` (used_month ≥ monthly_cap)
        ``unknown_user``         (tg_id not mapped to a users row)
        ``db_unavailable``       (fail-closed — session_factory missing
                                  or query raised)
        ``no_tg_id``             (caller_tid not supplied; e.g. the
                                  routing hook couldn't parse metadata)
    """

    allowed: bool
    remaining_usd: float
    reason: str


# ── public API ─────────────────────────────────────────────────────────────


async def check_budget(
    *,
    caller_tid: Optional[int],
    daily_cap_usd: float,
    monthly_cap_usd: float,
    estimated_cost_usd: float = 0.0,
) -> BudgetDecision:
    """Check whether this user can afford one more cloud call today.

    The post-call writer in ``cloud_cost.record_cloud_call`` debits the
    actual cost after the response returns. Without a pre-call
    reservation, two concurrent calls that each fit individually but
    exceed the cap together both pass the gate (Hypothesis 4 from
    ``/tmp/budget-cap-audit.md``). Phase E.8 closes that race window
    via ``estimated_cost_usd``: callers compute a conservative upper
    bound on this turn's cost and the gate rejects if
    ``used_today + estimated > daily_cap``.

    For backward compat, ``estimated_cost_usd=0.0`` (default) means
    "no reservation" — gate behaves identically to the pre-Phase-E.8
    version, blocking only after the cap is fully consumed.

    Fail-closed on any error: returns ``allowed=False`` with the
    specific reason so the caller can log it clearly.
    """
    if daily_cap_usd <= 0.0:
        # Plan has no cloud allowance — nothing to check, straight reject.
        return BudgetDecision(False, 0.0, "daily_cap_zero")

    if caller_tid is None:
        return BudgetDecision(False, 0.0, "no_tg_id")

    factory = _get_factory()
    if factory is None:
        log.warning("cloud_budget.no_factory", caller_tid=caller_tid)
        return BudgetDecision(False, 0.0, "db_unavailable")

    try:
        from sqlalchemy import select, text as _text

        from kycai.db.models import User, UserCloudBudget

        async with factory() as session:
            # 1. resolve tg_id → users.id (single SELECT, not cached —
            #    AutoRouterHook is invoked once per turn and today's
            #    traffic rate makes a cache unnecessary; revisit if the
            #    workload grows).
            result = await session.execute(
                select(User.id).where(User.telegram_id == caller_tid)
            )
            user_uuid = result.scalar_one_or_none()
            if user_uuid is None:
                return BudgetDecision(False, 0.0, "unknown_user")

            # 2. Read the current user_cloud_budget row. It may not
            #    exist yet (first cloud call) — treat that as "full
            #    daily cap remaining".
            result = await session.execute(
                _text(
                    """
                    SELECT
                        used_today_usd,
                        used_month_usd,
                        reset_day,
                        (reset_day < CURRENT_DATE) AS day_rolled,
                        (date_trunc('month', reset_day)
                            != date_trunc('month', CURRENT_DATE)) AS month_rolled
                    FROM user_cloud_budget
                    WHERE user_id = :uid
                    """
                ),
                {"uid": user_uuid},
            )
            row = result.first()

            if row is None:
                # No row yet — full daily cap remaining. The post-call
                # writer will INSERT..ON CONFLICT on the first debit.
                return BudgetDecision(True, float(daily_cap_usd), "ok")

            used_today = float(row.used_today_usd) if not row.day_rolled else 0.0
            used_month = float(row.used_month_usd) if not row.month_rolled else 0.0

            # Monthly cap check first — if we've hit the month cap, no
            # amount of daily rollover helps.
            if used_month >= monthly_cap_usd:
                return BudgetDecision(False, 0.0, "monthly_cap_exceeded")

            remaining = daily_cap_usd - used_today
            if remaining <= 0.0:
                return BudgetDecision(False, 0.0, "daily_cap_exceeded")

            # Phase E.8 race-window guard: reserve estimated cost up
            # front so a concurrent burst can't all pass the gate
            # before any of them write back. Conservative — may block
            # calls that would have actually fit (output shorter than
            # max_tokens).
            if estimated_cost_usd > 0.0 and remaining < estimated_cost_usd:
                return BudgetDecision(
                    False, remaining, "daily_cap_would_exceed"
                )

            return BudgetDecision(True, remaining, "ok")

    except Exception as exc:  # noqa: BLE001
        log.warning(
            "cloud_budget.check_failed",
            caller_tid=caller_tid,
            error=str(exc),
        )
        return BudgetDecision(False, 0.0, "db_unavailable")


# ── metrics glue ───────────────────────────────────────────────────────────


def record_block(*, reason: str, tier: str) -> None:
    """Record one blocked cloud promotion for Prometheus.

    Safe to call even when prometheus_client isn't available
    (metrics module no-ops).
    """
    try:
        from kycai.observability.metrics import inc_cloud_budget_blocked

        inc_cloud_budget_blocked(reason=reason, tier=tier)
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).debug(
            "cloud_budget.metrics_inc_failed",
            extra={"reason": reason, "tier": tier},
        )
