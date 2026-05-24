"""Prometheus metrics for the coder sandbox.

Gracefully no-ops when prometheus_client isn't installed (symmetric with
:mod:`kycai.observability.metrics`).
"""

from __future__ import annotations

try:
    import prometheus_client as prom  # type: ignore[import-untyped]

    _ENABLED = True

    sandbox_sessions_started = prom.Counter(
        "kycai_sandbox_sessions_started_total",
        "Sandbox container sessions started",
        ["tier"],
    )
    sandbox_sessions_reused = prom.Counter(
        "kycai_sandbox_sessions_reused_total",
        "Sandbox exec landed on an existing container",
        ["tier"],
    )
    sandbox_sessions_reaped = prom.Counter(
        "kycai_sandbox_sessions_reaped_total",
        "Sandbox sessions killed by the reaper",
        ["reason"],  # idle | orphan | lru_evict
    )
    sandbox_exec_duration = prom.Histogram(
        "kycai_sandbox_exec_duration_ms",
        "Wall-clock duration of one sandbox_exec call in ms",
        ["tier", "outcome"],  # outcome: ok | fail | timeout
        buckets=[50, 100, 250, 500, 1_000, 2_500, 5_000, 10_000, 30_000, 120_000],
    )
    sandbox_quota_blocked = prom.Counter(
        "kycai_sandbox_quota_blocked_total",
        "Requests denied because the per-tier daily cap was hit",
        ["tier"],
    )
    sandbox_oom = prom.Counter(
        "kycai_sandbox_oom_total",
        "Sandbox containers killed by the kernel OOM killer",
    )
    sandbox_escape_attempt = prom.Counter(
        "kycai_sandbox_escape_attempt_total",
        "Suspicious syscalls / paths detected from the sandbox",
        ["vector"],  # docker_sock | cloud_metadata | kernel_keyring | …
    )
    sandbox_install = prom.Counter(
        "kycai_sandbox_install_total",
        "Package-install operations from the coder agent",
        ["manager", "outcome"],
    )
    sandbox_concurrent = prom.Gauge(
        "kycai_sandbox_concurrent",
        "Current number of running sandbox containers",
    )

except ImportError:  # pragma: no cover
    _ENABLED = False

    class _Noop:
        def __getattr__(self, _name: str):  # noqa: ANN202
            return self

        def __call__(self, *args, **kwargs):  # noqa: ANN001, ANN002
            return self

    sandbox_sessions_started = _Noop()
    sandbox_sessions_reused = _Noop()
    sandbox_sessions_reaped = _Noop()
    sandbox_exec_duration = _Noop()
    sandbox_quota_blocked = _Noop()
    sandbox_oom = _Noop()
    sandbox_escape_attempt = _Noop()
    sandbox_install = _Noop()
    sandbox_concurrent = _Noop()
