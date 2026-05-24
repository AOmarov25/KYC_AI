"""Per-user daily quotas for tool invocations (search / fetch / admin).

Distinct from :mod:`kycai.rate_limit.limiter`: that module enforces
plan-tier LLM budgets (RPM / RPD / TPD). This one gates **tool** calls on
a simple daily counter per ``(user, tool)``. Keys live in the same Redis
but in the ``quota:`` namespace so the two systems don't collide.

Pattern mirrors :mod:`kycai.rate_limit.limiter`: redis is passed in
explicitly (no module-level singleton), limits come from ``get_settings()``
so monkeypatching in tests Just Works.
"""

from __future__ import annotations

from typing import Any, Literal

from kycai.config.plans import get_tool_quota
from kycai.config.settings import get_settings

# Phase G.2 — extended with ``ocr`` and ``voice`` tool classes for
# the PaddleOCR-VL + faster-whisper services. Per-tier daily caps in
# kycai.config.plans.TOOLS_QUOTA_MATRIX.
Tool = Literal["search", "fetch", "admin", "ocr", "voice"]

_DAILY_TTL = 86_400


class ToolQuotaError(Exception):
    """Raised when a user exceeds their daily tool quota."""


async def _incrby_with_ttl(redis: Any, key: str, amount: int, ttl: int) -> int:
    """INCRBY with TTL set only on first write."""
    val: int = await redis.incrby(key, amount)
    if val == amount:
        await redis.expire(key, ttl)
    return val


def _limit_for(tool: Tool, plan: str | None = None) -> int:
    """Return the daily cap for *tool*.

    *plan* — caller's plan-ladder name (or rate-limit-tier name; resolved
    via :func:`kycai.config.plans.get_tool_quota`). When ``None`` or
    unknown, falls back to the env-var defaults — i.e. the FREE-tier cap.

    Returns:
      * ``-1`` — unlimited (caller must short-circuit before any check/incr)
      * ``0``  — feature disabled (caller raises immediately)
      * ``>0`` — hard daily cap
    """
    if plan:
        cap = get_tool_quota(plan, tool)
        # Phase E.18 — get_tool_quota returns 0 only for explicitly disabled
        # rows; an unknown plan falls back to the ``free`` row which has
        # positive caps, so we can trust the value verbatim.
        if cap != 0 or _free_explicitly_disables(tool):
            return cap
    s = get_settings()
    if tool == "search":
        return s.tools_quota_search_daily
    if tool == "fetch":
        return s.tools_quota_fetch_daily
    if tool == "admin":
        return s.tools_quota_admin_daily
    if tool == "ocr":
        # Phase G.2 — env fallback uses the matrix free row directly
        # rather than introducing a new env var; falls through here
        # only if the plan is unknown AND the matrix free row is
        # missing the ``ocr`` key (which it has — 10/day).
        return get_tool_quota("free", "ocr")
    if tool == "voice":
        return get_tool_quota("free", "voice")
    raise ValueError(f"unknown tool: {tool}")


def _free_explicitly_disables(tool: Tool) -> bool:
    """True iff the matrix's ``free`` row sets *tool* to 0 (vs. unset).

    Lets ``_limit_for`` distinguish "matrix says disabled" from "matrix
    has no row, fall back to env defaults". Safety net — the project's
    own matrix never sets free=0 today, but the resolver semantics need
    to be explicit.
    """
    return get_tool_quota("free", tool) == 0


async def check_tool_quota(
    redis: Any,
    tid: int,
    tool: Tool,
    cost: int = 1,
    *,
    plan: str | None = None,
) -> None:
    """Raise :class:`ToolQuotaError` if *tid*'s daily quota for *tool* is exceeded.

    Optimistic increment — counter is not decremented on violation (slightly
    generous; avoids an extra Redis round-trip), same rationale as
    :mod:`kycai.rate_limit.limiter`.
    """
    limit = _limit_for(tool, plan=plan)
    if limit < 0:
        # Unlimited tier — skip both check and counter entirely.
        return
    if limit == 0:  # 0 means "disabled"
        raise ToolQuotaError(f"Инструмент «{tool}» отключён администратором.")
    key = f"quota:{tool}:{tid}"
    val = await _incrby_with_ttl(redis, key, cost, _DAILY_TTL)
    if val > limit:
        ttl = await redis.ttl(key)
        raise ToolQuotaError(
            f"Превышен дневной лимит {tool}: {val - cost}/{limit}. "
            f"Сброс через {ttl // 3600} ч {(ttl % 3600) // 60} мин."
        )


async def get_tool_usage(redis: Any, tid: int) -> dict[str, int]:
    """Return current daily counters for all three tools for *tid*."""
    out: dict[str, int] = {}
    for tool in ("search", "fetch", "admin"):
        raw = await redis.get(f"quota:{tool}:{tid}")
        out[tool] = int(raw) if raw else 0
    return out


# ── peek + increment split (Phase 5.3 executor pipeline) ─────────────────────
#
# The executor needs to check quota BEFORE calling the backend (so a
# search/fetch outage doesn't burn user quotas) and only charge the user
# AFTER a successful call. Previous ``check_tool_quota`` is the optimistic
# check+incr-in-one primitive; these two split it so the caller can stage
# peek → execute → incr and skip the incr on service errors.


async def peek_tool_quota(
    redis: Any,
    tid: int,
    tool: Tool,
    *,
    plan: str | None = None,
) -> None:
    """Raise :class:`ToolQuotaError` if the current counter for *tid*/*tool*
    already reached the configured limit. Does NOT increment.

    Used by the tool executor to gate calls before we hit the backend.
    Unlimited tiers (``limit == -1``) bypass the check entirely.
    """
    limit = _limit_for(tool, plan=plan)
    if limit < 0:
        return  # unlimited — no check
    if limit == 0:
        raise ToolQuotaError(f"Инструмент «{tool}» отключён администратором.")
    key = f"quota:{tool}:{tid}"
    raw = await redis.get(key)
    val = int(raw) if raw else 0
    if val >= limit:
        ttl = await redis.ttl(key)
        raise ToolQuotaError(
            f"Превышен дневной лимит {tool}: {val}/{limit}. "
            f"Сброс через {ttl // 3600} ч {(ttl % 3600) // 60} мин."
        )


async def increment_tool_usage(
    redis: Any,
    tid: int,
    tool: Tool,
    cost: int = 1,
    *,
    plan: str | None = None,
) -> int:
    """Increment the counter for *tid*/*tool* by *cost*; return new value.

    Unlimited tiers (``-1``) skip the increment entirely — there is no
    point spending Redis writes on a counter that's never read against a
    cap. Returns ``-1`` to signal "no counter kept" so callers that log
    usage can omit the line.

    TTL is set only on first write (same as rate_limit/limiter.py) — no
    TTL reset on subsequent increments.
    """
    if _limit_for(tool, plan=plan) < 0:
        return -1
    return await _incrby_with_ttl(redis, f"quota:{tool}:{tid}", cost, _DAILY_TTL)
