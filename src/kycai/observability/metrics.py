"""Prometheus metrics — no-op when prometheus_client is not installed."""

from __future__ import annotations

import time
from collections.abc import Generator
from contextlib import contextmanager

try:
    import prometheus_client as prom  # type: ignore[import-untyped]

    _ENABLED = True

    _requests = prom.Counter("kycai_requests_total", "Total LLM requests", ["model_role"])
    _errors = prom.Counter("kycai_errors_total", "Total errors", ["error_type"])
    _latency = prom.Histogram(
        "kycai_latency_ms",
        "LLM response latency in milliseconds",
        buckets=[100, 250, 500, 1000, 2500, 5000, 10000, 30000],
    )

    _api_requests = prom.Counter(
        "kycai_api_requests_total", "API HTTP requests", ["route", "method", "status"]
    )
    _api_errors = prom.Counter("kycai_api_errors_total", "API HTTP 5xx errors", ["route"])
    _api_latency = prom.Histogram(
        "kycai_api_latency_ms",
        "API route latency in milliseconds",
        ["route", "method"],
        buckets=[5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000],
    )
    _redis_ping_ms = prom.Gauge("kycai_redis_ping_ms", "Redis ping latency in milliseconds")
    _postgres_ping_ms = prom.Gauge(
        "kycai_postgres_ping_ms", "Postgres ping latency in milliseconds"
    )
    _telegram_polling_lag_ms = prom.Gauge(
        "kycai_telegram_polling_lag_ms", "Telegram polling update lag"
    )
    _telegram_requests = prom.Counter(
        "kycai_telegram_requests_total",
        "Telegram handler requests",
        ["handler", "update_type", "status"],
    )
    _telegram_errors = prom.Counter(
        "kycai_telegram_errors_total",
        "Telegram handler errors",
        ["handler", "update_type", "error_type"],
    )
    _telegram_latency = prom.Histogram(
        "kycai_telegram_latency_ms",
        "Telegram handler latency in milliseconds",
        ["handler", "update_type"],
        buckets=[5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000],
    )
    _zeroclaw_operations = prom.Counter(
        "kycai_zeroclaw_operations_total",
        "ZeroClaw service operations",
        ["operation", "status"],
    )
    _zeroclaw_errors = prom.Counter(
        "kycai_zeroclaw_errors_total",
        "ZeroClaw service errors",
        ["operation", "error_type"],
    )
    _zeroclaw_latency = prom.Histogram(
        "kycai_zeroclaw_latency_ms",
        "ZeroClaw operation latency in milliseconds",
        ["operation"],
        buckets=[5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000, 30000],
    )
    _billing_operations = prom.Counter(
        "kycai_billing_operations_total",
        "Billing operations",
        ["operation", "status"],
    )
    _billing_errors = prom.Counter(
        "kycai_billing_errors_total",
        "Billing errors",
        ["operation", "error_type"],
    )
    # Phase 12 commerce metrics (commit 10).
    _invoices_created = prom.Counter(
        "kycai_invoices_created_total",
        "Billing invoices created",
        ["plan", "method"],
    )
    _invoices_paid = prom.Counter(
        "kycai_invoices_paid_total",
        "Billing invoices transitioned to paid",
        ["plan", "method"],
    )
    _invoices_expired = prom.Counter(
        "kycai_invoices_expired_total",
        "Billing invoices that expired before payment",
        ["plan"],
    )
    _plan_upgrades = prom.Counter(
        "kycai_plan_upgrades_total",
        "User plan transitions",
        ["from_plan", "to_plan"],
    )
    _api_keys_created = prom.Counter(
        "kycai_api_keys_created_total",
        "Public API keys minted",
        ["tier"],
    )
    _api_keys_revoked = prom.Counter(
        "kycai_api_keys_revoked_total",
        "Public API keys revoked",
    )
    _active_subscriptions = prom.Gauge(
        "kycai_active_subscriptions",
        "Count of users on each plan (refreshed by background job)",
        ["plan"],
    )
    # Phase 5.3 — which provider won a web_search call (≥1 result returned).
    # Tool-level outcome is recorded by kycai.security.audit; this counter
    # is additive info the outer executor cannot observe.
    _search_provider_wins = prom.Counter(
        "kycai_search_provider_wins_total",
        "Provider that returned >=1 result for a web_search call",
        ["provider"],
    )
    # Phase 5.3 B.3 — agent loop observability.
    _heuristic_signals = prom.Counter(
        "kycai_heuristic_signals_total",
        "Pre-router signal distribution",
        ["signal"],
    )
    _search_missed = prom.Counter(
        "kycai_search_missed_total",
        "strong_yes queries where the LLM did not call web_search",
    )
    _agent_iterations = prom.Histogram(
        "kycai_agent_loop_iterations",
        "Iterations per conversation until final answer",
        buckets=[1, 2, 3, 4, 5, 6, 8, 10],
    )
    # Phase 5.4 — strong_yes runs that called web_search but never web_fetch.
    # Observability only; the system prompt is the enforcement channel.
    _search_without_fetch = prom.Counter(
        "kycai_search_without_fetch_total",
        "strong_yes runs that used web_search but never called web_fetch",
    )
    # Phase 5.5 — which fetch backend served a web_fetch call
    _fetch_backend_wins = prom.Counter(
        "kycai_fetch_backend_wins_total",
        "Fetch backend that returned usable content",
        ["backend"],
    )
    # Phase 7A — Crawl4AI + ReaderLM-v2 client metrics (fetch cascade
    # replacement for Jina Reader).
    _crawl4ai_latency = prom.Histogram(
        "kycai_crawl4ai_fetch_seconds",
        "Seconds spent in a single Crawl4AI /md call",
        buckets=(0.1, 0.25, 0.5, 1, 2, 3, 5, 10, 20, 30, 60),
    )
    _crawl4ai_failures = prom.Counter(
        "kycai_crawl4ai_failures_total",
        "Crawl4AI /md call ended in error or empty markdown",
        ["reason"],
    )
    _readerlm_latency = prom.Histogram(
        "kycai_readerlm_latency_seconds",
        "Seconds spent in a single ReaderLM-v2 HTML->MD call",
        buckets=(0.2, 0.5, 1, 2, 5, 10, 20, 30, 60),
    )
    _readerlm_failures = prom.Counter(
        "kycai_readerlm_failures_total",
        "ReaderLM-v2 HTML->MD call ended in error",
        ["reason"],
    )
    # Phase A' — skills hydration counter. Tracks which skill packs got
    # injected into which context so the dashboard can answer "is the
    # skill actually firing?" and "is one skill dominating?".
    _skills_injected = prom.Counter(
        "kycai_skills_injected_total",
        "Skill packs injected into extra_system on a user turn",
        ["skill", "context"],
    )
    _skills_skipped = prom.Counter(
        "kycai_skills_skipped_total",
        "Turns where skills were considered but not injected",
        ["reason"],
    )

    # Stage 5.0 prerequisite — cloud (OpenRouter) cost tracking. Every
    # cloud inference turn adds to the cumulative USD counter and records
    # a latency observation; Grafana panels off these drive the operator's
    # "can I safely enable CLOUD_ROUTING_ENABLED?" decision.
    _cloud_call_cost_usd = prom.Counter(
        "kycai_cloud_call_cost_usd_total",
        "Cumulative USD spent on cloud (OpenRouter) inference calls",
        ["model_alias"],
    )
    _cloud_call_latency = prom.Histogram(
        "kycai_cloud_call_latency_ms",
        "End-to-end latency of cloud inference calls in milliseconds",
        ["model_alias"],
        buckets=[100, 250, 500, 1000, 2500, 5000, 10000, 30000, 60000],
    )
    _cloud_call_skipped = prom.Counter(
        "kycai_cloud_call_skipped_total",
        "Cloud calls the cost writer skipped (usage missing, etc.)",
        ["reason", "model_alias"],
    )
    _cloud_budget_blocked = prom.Counter(
        "kycai_cloud_budget_blocked_total",
        "Cloud promotions the pre-call budget gate blocked",
        ["reason", "tier"],
    )

    # Phase C.0 — sub-agent framework. Parent agent_loop delegates to
    # specialists (planner for now); each specialist run lands in these
    # series so the dashboard can answer "how often does the planner
    # fire?" and "does it fail fast or time out?".
    _subagent_runs = prom.Counter(
        "kycai_subagent_runs_total",
        "Sub-agent executions",
        ["type", "success"],
    )
    _subagent_latency = prom.Histogram(
        "kycai_subagent_latency_ms",
        "Sub-agent end-to-end execution latency in milliseconds",
        ["type"],
        buckets=[100, 500, 1000, 2000, 5000, 10000, 30000, 60000],
    )
    _subagent_iterations = prom.Histogram(
        "kycai_subagent_iterations_used",
        "Sub-agent iterations consumed before terminating",
        ["type"],
        buckets=[1, 2, 3, 5, 8, 10],
    )

except ImportError:
    prom = None  # type: ignore[assignment]
    _ENABLED = False
    _requests = _errors = _latency = None  # type: ignore[assignment]
    _api_requests = _api_errors = _api_latency = None  # type: ignore[assignment]
    _redis_ping_ms = _postgres_ping_ms = _telegram_polling_lag_ms = None  # type: ignore[assignment]
    _telegram_requests = _telegram_errors = _telegram_latency = None  # type: ignore[assignment]
    _zeroclaw_operations = _zeroclaw_errors = _zeroclaw_latency = None  # type: ignore[assignment]
    _billing_operations = _billing_errors = None  # type: ignore[assignment]
    _invoices_created = _invoices_paid = _invoices_expired = None  # type: ignore[assignment]
    _plan_upgrades = _api_keys_created = _api_keys_revoked = None  # type: ignore[assignment]
    _active_subscriptions = None  # type: ignore[assignment]
    _search_provider_wins = None  # type: ignore[assignment]
    _heuristic_signals = _search_missed = _agent_iterations = None  # type: ignore[assignment]
    _search_without_fetch = _fetch_backend_wins = None  # type: ignore[assignment]
    _crawl4ai_latency = _crawl4ai_failures = None  # type: ignore[assignment]
    _readerlm_latency = _readerlm_failures = None  # type: ignore[assignment]
    _skills_injected = _skills_skipped = None  # type: ignore[assignment]
    _subagent_runs = _subagent_latency = _subagent_iterations = None  # type: ignore[assignment]
    _cloud_call_cost_usd = _cloud_call_latency = _cloud_call_skipped = None  # type: ignore[assignment]
    _cloud_budget_blocked = None  # type: ignore[assignment]


def inc_requests(model_role: str = "chat") -> None:
    if _ENABLED and _requests is not None:
        _requests.labels(model_role=model_role).inc()


def inc_errors(error_type: str = "unknown") -> None:
    if _ENABLED and _errors is not None:
        _errors.labels(error_type=error_type).inc()


def observe_latency(ms: float) -> None:
    if _ENABLED and _latency is not None:
        _latency.observe(ms)


def observe_api_request(route: str, method: str, status: int, latency_ms: float) -> None:
    if not _ENABLED:
        return
    if _api_requests is not None:
        _api_requests.labels(route=route, method=method, status=str(status)).inc()
    if _api_latency is not None:
        _api_latency.labels(route=route, method=method).observe(latency_ms)
    if status >= 500 and _api_errors is not None:
        _api_errors.labels(route=route).inc()


def set_redis_ping_ms(ms: float) -> None:
    if _ENABLED and _redis_ping_ms is not None:
        _redis_ping_ms.set(ms)


def set_postgres_ping_ms(ms: float) -> None:
    if _ENABLED and _postgres_ping_ms is not None:
        _postgres_ping_ms.set(ms)


def set_telegram_polling_lag_ms(ms: float) -> None:
    if _ENABLED and _telegram_polling_lag_ms is not None:
        _telegram_polling_lag_ms.set(ms)


def observe_telegram_handler(
    *,
    handler: str,
    update_type: str,
    status: str,
    latency_ms: float,
) -> None:
    if not _ENABLED:
        return
    if _telegram_requests is not None:
        _telegram_requests.labels(handler=handler, update_type=update_type, status=status).inc()
    if _telegram_latency is not None:
        _telegram_latency.labels(handler=handler, update_type=update_type).observe(latency_ms)


def observe_telegram_handler_error(
    *,
    handler: str,
    update_type: str,
    error_type: str,
) -> None:
    if _ENABLED and _telegram_errors is not None:
        _telegram_errors.labels(
            handler=handler,
            update_type=update_type,
            error_type=error_type,
        ).inc()


def observe_zeroclaw_operation(*, operation: str, status: str, latency_ms: float) -> None:
    if not _ENABLED:
        return
    if _zeroclaw_operations is not None:
        _zeroclaw_operations.labels(operation=operation, status=status).inc()
    if _zeroclaw_latency is not None:
        _zeroclaw_latency.labels(operation=operation).observe(latency_ms)


def observe_zeroclaw_error(*, operation: str, error_type: str) -> None:
    if _ENABLED and _zeroclaw_errors is not None:
        _zeroclaw_errors.labels(operation=operation, error_type=error_type).inc()


def observe_billing_operation(*, operation: str, status: str) -> None:
    if _ENABLED and _billing_operations is not None:
        _billing_operations.labels(operation=operation, status=status).inc()


def observe_billing_error(*, operation: str, error_type: str) -> None:
    if _ENABLED and _billing_errors is not None:
        _billing_errors.labels(operation=operation, error_type=error_type).inc()


# ── Phase 12 commerce metric helpers ────────────────────────────────────────


def inc_invoice_created(*, plan: str, method: str) -> None:
    if _ENABLED and _invoices_created is not None:
        _invoices_created.labels(plan=plan, method=method).inc()


def inc_invoice_paid(*, plan: str, method: str) -> None:
    if _ENABLED and _invoices_paid is not None:
        _invoices_paid.labels(plan=plan, method=method).inc()


def inc_invoice_expired(*, plan: str) -> None:
    if _ENABLED and _invoices_expired is not None:
        _invoices_expired.labels(plan=plan).inc()


def inc_plan_upgrade(*, from_plan: str, to_plan: str) -> None:
    if _ENABLED and _plan_upgrades is not None:
        _plan_upgrades.labels(from_plan=from_plan, to_plan=to_plan).inc()


def inc_api_key_created(*, tier: str) -> None:
    if _ENABLED and _api_keys_created is not None:
        _api_keys_created.labels(tier=tier).inc()


def inc_api_key_revoked() -> None:
    if _ENABLED and _api_keys_revoked is not None:
        _api_keys_revoked.inc()


def set_active_subscriptions(*, plan: str, count: int) -> None:
    if _ENABLED and _active_subscriptions is not None:
        _active_subscriptions.labels(plan=plan).set(count)


class _Timer:
    elapsed_ms: float = 0.0


@contextmanager
def timed() -> Generator[_Timer, None, None]:
    t = _Timer()
    start = time.monotonic()
    try:
        yield t
    finally:
        t.elapsed_ms = (time.monotonic() - start) * 1000


def make_metrics_response():
    if not _ENABLED or prom is None:
        return None

    from fastapi import Response

    return Response(prom.generate_latest(), media_type=prom.CONTENT_TYPE_LATEST)


def inc_search_provider_win(provider: str) -> None:
    """Increment the counter for whichever provider first returned results."""
    if _ENABLED and _search_provider_wins is not None:
        _search_provider_wins.labels(provider=provider).inc()


def inc_heuristic_signal(signal: str) -> None:
    if _ENABLED and _heuristic_signals is not None:
        _heuristic_signals.labels(signal=signal).inc()


def inc_search_missed() -> None:
    if _ENABLED and _search_missed is not None:
        _search_missed.inc()


def observe_agent_iterations(n: int) -> None:
    if _ENABLED and _agent_iterations is not None:
        _agent_iterations.observe(n)


def inc_search_without_fetch() -> None:
    if _ENABLED and _search_without_fetch is not None:
        _search_without_fetch.inc()


def inc_fetch_backend_win(backend: str) -> None:
    """Phase 5.5 — record which fetch backend served a web_fetch request."""
    if _ENABLED and _fetch_backend_wins is not None:
        _fetch_backend_wins.labels(backend=backend).inc()


def inc_skill_injected(*, skill: str, context: str) -> None:
    """Phase A' — record a skill pack hydrating into extra_system."""
    if _ENABLED and _skills_injected is not None:
        _skills_injected.labels(skill=skill, context=context).inc()


def inc_skill_skipped(reason: str) -> None:
    """Phase A' — record a turn where skills were considered but not injected.

    Reasons: "disabled_flag", "non_admin_gate", "no_match", "registry_empty".
    """
    if _ENABLED and _skills_skipped is not None:
        _skills_skipped.labels(reason=reason).inc()


def observe_crawl4ai_latency(seconds: float) -> None:
    """Phase 7A — record Crawl4AI /md call latency."""
    if _ENABLED and _crawl4ai_latency is not None:
        _crawl4ai_latency.observe(seconds)


def inc_crawl4ai_failure(reason: str) -> None:
    """Phase 7A — record a Crawl4AI /md failure bucketed by reason tag."""
    if _ENABLED and _crawl4ai_failures is not None:
        _crawl4ai_failures.labels(reason=reason).inc()


def observe_readerlm_latency(seconds: float) -> None:
    """Phase 7A — record ReaderLM-v2 HTML→MD call latency."""
    if _ENABLED and _readerlm_latency is not None:
        _readerlm_latency.observe(seconds)


def inc_readerlm_failure(reason: str) -> None:
    """Phase 7A — record a ReaderLM-v2 HTML→MD failure bucketed by reason tag."""
    if _ENABLED and _readerlm_failures is not None:
        _readerlm_failures.labels(reason=reason).inc()


# ── Phase C.0 — sub-agent framework helpers ────────────────────────────────


def inc_subagent_run(*, type: str, success: bool) -> None:
    """Record a sub-agent execution (planner, future specialists)."""
    if _ENABLED and _subagent_runs is not None:
        _subagent_runs.labels(type=type, success=str(success).lower()).inc()


def observe_subagent_latency(*, type: str, ms: float) -> None:
    """Record sub-agent end-to-end latency."""
    if _ENABLED and _subagent_latency is not None:
        _subagent_latency.labels(type=type).observe(ms)


def observe_subagent_iterations(*, type: str, n: int) -> None:
    """Record iterations consumed by a sub-agent before terminating."""
    if _ENABLED and _subagent_iterations is not None:
        _subagent_iterations.labels(type=type).observe(n)


# ── Stage 5.0 — cloud cost tracking helpers ────────────────────────────────


def inc_cloud_call_cost(*, model_alias: str, cost_usd: float) -> None:
    """Record the USD cost of one cloud (OpenRouter) inference turn."""
    if _ENABLED and _cloud_call_cost_usd is not None:
        _cloud_call_cost_usd.labels(model_alias=model_alias).inc(cost_usd)


def observe_cloud_call_latency(*, model_alias: str, latency_ms: float) -> None:
    """Record end-to-end latency of one cloud inference turn."""
    if _ENABLED and _cloud_call_latency is not None:
        _cloud_call_latency.labels(model_alias=model_alias).observe(latency_ms)


def inc_cloud_call_skipped(*, reason: str, model_alias: str) -> None:
    """Record a cloud call the cost writer couldn't account (missing usage, etc.)."""
    if _ENABLED and _cloud_call_skipped is not None:
        _cloud_call_skipped.labels(reason=reason, model_alias=model_alias).inc()


def inc_cloud_budget_blocked(*, reason: str, tier: str) -> None:
    """Record a cloud promotion the pre-call budget gate blocked.

    Reason values mirror ``cloud_budget.BudgetDecision.reason`` — e.g.
    ``daily_cap_exceeded``, ``monthly_cap_exceeded``, ``unknown_user``,
    ``db_unavailable``. Tier helps distinguish free-tier misconfigs
    (should be 100% blocked, ``daily_cap_zero``) from paid-tier
    real budget exhaustion.
    """
    if _ENABLED and _cloud_budget_blocked is not None:
        _cloud_budget_blocked.labels(reason=reason, tier=tier).inc()
