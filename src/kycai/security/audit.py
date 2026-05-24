"""Prometheus metrics + structlog events for tool invocations (Phase 5.3).

Counters register into the default ``prometheus_client`` registry used by
:mod:`kycai.observability.metrics`, so the telegram-bot's
``:9108/metrics`` endpoint exposes them automatically — no separate
``/metrics`` handler to wire up.
"""

from __future__ import annotations

import time
from collections.abc import Generator
from contextlib import contextmanager

import structlog

try:
    import prometheus_client as prom  # type: ignore[import-untyped]

    _ENABLED = True

    _tool_requests = prom.Counter(
        "kycai_tool_requests_total",
        "Tool invocations by outcome",
        ["tool", "outcome"],
    )
    _tool_latency = prom.Histogram(
        "kycai_tool_latency_seconds",
        "Tool execution latency in seconds",
        ["tool"],
        buckets=[0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0],
    )
    _guardrail_blocks = prom.Counter(
        "kycai_guardrail_blocks_total",
        "Guardrail denials by category",
        ["category"],
    )
except ImportError:
    prom = None  # type: ignore[assignment]
    _ENABLED = False
    _tool_requests = _tool_latency = _guardrail_blocks = None  # type: ignore[assignment]

log = structlog.get_logger(__name__)


def record_tool_call(
    *,
    tool: str,
    outcome: str,
    latency_s: float,
    user_id: str | None = None,
    reason: str | None = None,
) -> None:
    """Record one tool invocation.

    ``outcome`` ∈ {"ok", "blocked", "quota", "error"}; used both as the
    Prom counter label and as a structured-log field. ``reason`` is a free
    text detail (e.g. the guardrail category or the upstream error class)
    that goes to the audit log but is not included as a metric label to
    keep cardinality bounded.
    """
    if _ENABLED and _tool_requests is not None:
        _tool_requests.labels(tool=tool, outcome=outcome).inc()
    if _ENABLED and _tool_latency is not None:
        _tool_latency.labels(tool=tool).observe(latency_s)
    log.info(
        "tool.call",
        tool=tool,
        outcome=outcome,
        latency_s=round(latency_s, 3),
        user_id=user_id,
        reason=reason,
    )


def record_guardrail_block(
    category: str,
    *,
    detail: str,
    user_id: str | None = None,
) -> None:
    """Record a guardrail block. ``detail`` is for the log, never for the model."""
    if _ENABLED and _guardrail_blocks is not None:
        _guardrail_blocks.labels(category=category).inc()
    log.warning("guardrail.block", category=category, detail=detail, user_id=user_id)


@contextmanager
def tool_timer() -> Generator[dict[str, float], None, None]:
    """Context manager that measures elapsed wall time.

    Usage::

        with tool_timer() as t:
            result = await do_something()
        record_tool_call(..., latency_s=t["elapsed"])
    """
    start = time.monotonic()
    d: dict[str, float] = {"elapsed": 0.0}
    try:
        yield d
    finally:
        d["elapsed"] = time.monotonic() - start
