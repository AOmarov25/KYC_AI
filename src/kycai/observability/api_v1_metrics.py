"""Phase 11 /api/v1 Prometheus metrics.

Kept in its own module so Phase 11 observability additions stay
distinct from the Phase 1-10 metric surface in
:mod:`kycai.observability.metrics`. When prometheus_client is
unavailable (the metrics package gates on that), every observer
becomes a no-op — matching the existing pattern.

Label sets
----------
Kept deliberately low-cardinality:
* ``endpoint`` — the Phase 11 endpoint group (``notes`` / ``search`` /
  ``folders`` / ``links`` / ``revisions`` / ``me`` / ``api-keys``).
  NOT the full path; we don't want per-note-id labels.
* ``method`` — HTTP verb.
* ``status`` — HTTP status code as a string.
* ``auth_method`` — ``jwt`` / ``api_key`` / ``anon`` (health).
* ``tier`` — plan name (free / pro / zeroclaw / enterprise).
* ``limit_type`` — ``rpm`` / ``rpd`` / ``tpd`` / ``burst`` for the
  rate-limit-hits counter.
"""

from __future__ import annotations

try:  # pragma: no cover - import guard matches observability.metrics
    import prometheus_client as prom

    _api_v1_requests = prom.Counter(
        "kycai_api_v1_requests_total",
        "Total /api/v1 requests, labelled by endpoint group, method, status, auth method.",
        ["endpoint", "method", "status", "auth_method"],
    )
    _api_v1_duration = prom.Histogram(
        "kycai_api_v1_request_duration_seconds",
        "/api/v1 request duration (seconds), labelled by endpoint group + method.",
        ["endpoint", "method"],
        buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
    )
    _api_v1_rate_limit_hits = prom.Counter(
        "kycai_api_v1_rate_limit_hits_total",
        "Number of times a /api/v1 request tripped the vault_api rate limit.",
        ["limit_type", "tier"],
    )
    _api_v1_tokens_consumed = prom.Counter(
        "kycai_api_v1_tokens_consumed_total",
        "vault_api.tpd tokens consumed on RAG-powered /api/v1 endpoints.",
        ["endpoint", "tier"],
    )
    _api_v1_api_keys_active = prom.Gauge(
        "kycai_api_v1_api_keys_active_total",
        "Number of non-revoked, non-expired API keys per tier.",
        ["tier"],
    )

    _ENABLED = True

except ImportError:  # pragma: no cover
    _ENABLED = False


# ── endpoint-group helpers ──────────────────────────────────────────────────


_V1_PREFIX = "/api/v1/"


def endpoint_group(path: str) -> str:
    """Collapse a /api/v1 path onto its top-level group.

    ``/api/v1/notes/abc/revisions/3`` → ``notes`` (NOT ``revisions``)
    because the primary resource is the note; the revision segment is
    a sub-resource under it. ``/api/v1/links/broken`` → ``links``.
    """
    if not path.startswith(_V1_PREFIX):
        return "other"
    rest = path[len(_V1_PREFIX):]
    if not rest:
        return "root"
    head = rest.split("/", 1)[0]
    return head or "root"


# ── observer helpers ────────────────────────────────────────────────────────


def observe_api_v1_request(
    *,
    path: str,
    method: str,
    status: int,
    auth_method: str,
    latency_seconds: float,
) -> None:
    """Record one /api/v1 request.

    Called from the HTTP middleware once per request AFTER the response
    status is known. ``auth_method`` comes from the AuthContext when
    auth succeeded; for failures (401 / 403 etc.) pass ``"anon"`` —
    we don't know which credential shape they tried, and the label
    cardinality stays capped.
    """
    if not _ENABLED:
        return
    group = endpoint_group(path)
    _api_v1_requests.labels(
        endpoint=group, method=method, status=str(status), auth_method=auth_method
    ).inc()
    _api_v1_duration.labels(endpoint=group, method=method).observe(latency_seconds)


def observe_rate_limit_hit(*, limit_type: str, tier: str) -> None:
    if not _ENABLED:
        return
    _api_v1_rate_limit_hits.labels(limit_type=limit_type, tier=tier).inc()


def observe_tokens_consumed(*, path: str, tier: str, tokens: int) -> None:
    if not _ENABLED or tokens <= 0:
        return
    _api_v1_tokens_consumed.labels(endpoint=endpoint_group(path), tier=tier).inc(
        tokens
    )


def set_active_api_keys(*, tier: str, value: int) -> None:
    if not _ENABLED:
        return
    _api_v1_api_keys_active.labels(tier=tier).set(value)
