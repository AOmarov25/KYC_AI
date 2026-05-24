"""Phase 6A — Prometheus gauges + counters for eval runs.

Separate module from observability/metrics so eval imports don't drag
the whole agent-loop surface. Shares the same default prometheus_client
registry, so :9108/metrics on the bot container exposes these.
"""

from __future__ import annotations

import os

try:
    import prometheus_client as prom  # type: ignore[import-untyped]
    from prometheus_client import CollectorRegistry, push_to_gateway  # type: ignore[import-untyped]

    _ENABLED = True
    # Use a LOCAL registry so multiple invocations of the eval runner
    # don't accumulate stale label sets across subprocess lifetimes.
    # On run completion push_to_gateway ships the snapshot.
    _registry = CollectorRegistry()
    _accuracy = prom.Gauge(
        "kycai_eval_accuracy",
        "Last eval-run accuracy (pass rate) per category",
        ["category"],
        registry=_registry,
    )
    _failed_total = prom.Counter(
        "kycai_eval_queries_failed_total",
        "Cumulative failed queries per category (this run)",
        ["category"],
        registry=_registry,
    )
    _last_run_ts = prom.Gauge(
        "kycai_eval_last_run_timestamp",
        "Unix seconds of the last eval run",
        registry=_registry,
    )
    # INT-2: cases where external ground truth (CoinGecko / Open-Meteo /
    # Wikipedia) didn't respond — excluded from accuracy numerator+denominator.
    _skipped_total = prom.Counter(
        "kycai_eval_cases_skipped_total",
        "Cases skipped due to ground-truth API unavailable",
        ["category"],
        registry=_registry,
    )
except ImportError:
    prom = None  # type: ignore[assignment]
    CollectorRegistry = None  # type: ignore[assignment]
    push_to_gateway = None  # type: ignore[assignment]
    _ENABLED = False
    _registry = None  # type: ignore[assignment]
    _accuracy = _failed_total = _last_run_ts = None  # type: ignore[assignment]
    _skipped_total = None  # type: ignore[assignment]


def set_accuracy(category: str, value: float) -> None:
    if _ENABLED and _accuracy is not None:
        _accuracy.labels(category=category).set(value)


def inc_failed(category: str, n: int) -> None:
    if _ENABLED and _failed_total is not None and n > 0:
        _failed_total.labels(category=category).inc(n)


def set_last_run_timestamp(ts: int) -> None:
    if _ENABLED and _last_run_ts is not None:
        _last_run_ts.set(ts)


def inc_skipped(category: str, n: int) -> None:
    if _ENABLED and _skipped_total is not None and n > 0:
        _skipped_total.labels(category=category).inc(n)


def push_snapshot(job: str = "kycai_eval") -> None:
    """Ship the run's gauges/counter to Pushgateway.

    Reads ``PUSHGATEWAY_URL`` env (default ``prometheus-pushgateway:9091``).
    Silent on failure — eval result JSON is the authoritative record; the
    push is advisory-metric only.
    """
    if not _ENABLED or _registry is None or push_to_gateway is None:
        return
    gw = os.environ.get("PUSHGATEWAY_URL", "prometheus-pushgateway:9091")
    try:
        push_to_gateway(gw, job=job, registry=_registry)
    except Exception:
        # Do not let a metrics push failure mask eval results.
        pass
