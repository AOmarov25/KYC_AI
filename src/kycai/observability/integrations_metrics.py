"""Phase I8 — cloud-integrations Prometheus metrics.

Mirrors the no-op-when-prometheus-client-missing pattern from
``observability.metrics`` / ``observability.api_v1_metrics``.  Labels
are kept low-cardinality:

* ``provider`` — one of the 6 + ``_mock``.
* ``operation`` — adapter method name (``list_resources``, ``read_resource``,
  ``write_resource``, ``search``, ``get_usage``, ``refresh``, ``revoke``).
* ``outcome`` — ``ok`` / ``unavailable`` / ``error``.
* ``intent`` — for state-machine metrics: ``connect`` / ``reconnect`` /
  ``scope_upgrade``.

Five metrics:

* ``cloud_oauth_state_active`` (gauge) — current count of in-flight
  state tokens; sampled from Redis on /metrics scrape via a helper.
* ``cloud_token_refresh_total`` (counter) — refresh attempts.
* ``cloud_api_calls_total`` (counter) — every provider HTTP call.
* ``cloud_api_latency_seconds`` (histogram) — call wall-clock.
* ``cloud_ingest_lag_seconds`` (gauge) — max lag between now and the
  next due ingest sub; sampled on scrape.
"""

from __future__ import annotations

import time
from contextlib import contextmanager
from typing import Iterator


try:  # pragma: no cover — import guard matches sibling modules
    import prometheus_client as prom

    _state_active = prom.Gauge(
        "cloud_oauth_state_active",
        "OAuth state tokens currently in-flight (10-min TTL).",
    )
    _refresh_total = prom.Counter(
        "cloud_token_refresh_total",
        "Refresh-token exchange attempts, labelled by provider + outcome.",
        ["provider", "outcome"],
    )
    _api_calls = prom.Counter(
        "cloud_api_calls_total",
        "Cloud-integration provider HTTP calls.",
        ["provider", "operation", "outcome"],
    )
    _api_latency = prom.Histogram(
        "cloud_api_latency_seconds",
        "Cloud-integration provider HTTP call latency.",
        ["provider", "operation"],
        buckets=(0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0),
    )
    _ingest_lag = prom.Gauge(
        "cloud_ingest_lag_seconds",
        "Max lag between now and the next due ingest subscription.",
    )

    def set_state_active(n: int) -> None:
        _state_active.set(max(0, n))

    def record_refresh(provider: str, outcome: str) -> None:
        _refresh_total.labels(provider=provider, outcome=outcome).inc()

    def record_api_call(provider: str, operation: str, outcome: str) -> None:
        _api_calls.labels(
            provider=provider, operation=operation, outcome=outcome
        ).inc()

    def observe_api_latency(provider: str, operation: str, seconds: float) -> None:
        _api_latency.labels(
            provider=provider, operation=operation
        ).observe(max(0.0, seconds))

    def set_ingest_lag(seconds: float) -> None:
        _ingest_lag.set(max(0.0, seconds))

except ImportError:  # pragma: no cover — exercised in installs w/o prometheus
    def set_state_active(n: int) -> None: ...

    def record_refresh(provider: str, outcome: str) -> None: ...

    def record_api_call(provider: str, operation: str, outcome: str) -> None: ...

    def observe_api_latency(provider: str, operation: str, seconds: float) -> None: ...

    def set_ingest_lag(seconds: float) -> None: ...


@contextmanager
def track_api_call(provider: str, operation: str) -> Iterator[dict]:
    """Context manager that records both latency and a call-counter
    increment.  Usage::

        with track_api_call("gdrive", "list_resources") as ctx:
            try:
                result = await adapter.list_resources(...)
                ctx["outcome"] = "ok"
            except IntegrationUnavailable:
                ctx["outcome"] = "unavailable"
                raise
            except Exception:
                ctx["outcome"] = "error"
                raise

    The default outcome is ``"error"`` — callers must opt-in to ``ok``
    so a thrown exception in untracked codepaths still surfaces."""
    ctx: dict = {"outcome": "error"}
    t0 = time.monotonic()
    try:
        yield ctx
    finally:
        elapsed = time.monotonic() - t0
        observe_api_latency(provider, operation, elapsed)
        record_api_call(provider, operation, str(ctx.get("outcome", "error")))
