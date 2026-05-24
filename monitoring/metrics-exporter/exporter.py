"""KycAI business metrics exporter — Phase 9C.

Standalone Prometheus exporter decoupled from the bot process. Connects
directly to the kycai Postgres database (SELECT-only; transactions are
forced read-only via `SET TRANSACTION READ ONLY`) and refreshes a catalog
of business gauges on a fixed interval.

Why a separate process:
- Bot restarts and scheduler blips don't create gaps in business metrics
- A hang in exporter SQL cannot back-pressure the Telegram event loop
- Clear security boundary: this container has DB read access and nothing else

The metrics are grouped by concern:
- users_*      — population, growth, activity (MAU/WAU), plan distribution
- vault_*      — note counts, disk usage, embedding backlog
- revenue_*    — crude monthly revenue estimate from plan × price table
- exporter_*   — self-monitoring so we can alert if the scraper itself stalls
"""
from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
import time
from collections.abc import Mapping
from typing import Any

import asyncpg
from prometheus_client import CollectorRegistry, Counter, Gauge, start_http_server

logger = logging.getLogger("kycai.metrics_exporter")

DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql://kycai:kycai@postgres:5432/kycai",
)
METRICS_PORT = int(os.environ.get("METRICS_PORT", "9201"))
UPDATE_INTERVAL_SECONDS = int(os.environ.get("UPDATE_INTERVAL_SECONDS", "60"))
QUERY_TIMEOUT_SECONDS = float(os.environ.get("QUERY_TIMEOUT_SECONDS", "15"))

# Monthly pricing in USD per plan. Free is always $0. Unknowns default to 0.
# Overridable via env so the business side can tune without a rebuild.
PRICING_USD_MONTHLY: dict[str, float] = {
    "free": 0.0,
    "pro": float(os.environ.get("REVENUE_PRO_USD", "20")),
    "zeroclaw": float(os.environ.get("REVENUE_ZEROCLAW_USD", "50")),
    "enterprise": float(os.environ.get("REVENUE_ENTERPRISE_USD", "500")),
}

# Known plan label set. Used to pre-register label children so gauges emit 0
# for plans with no rows (otherwise Grafana panels show "no data" instead of 0).
KNOWN_PLANS: tuple[str, ...] = ("free", "pro", "zeroclaw", "enterprise")


# ── Metric registry ───────────────────────────────────────────────────────────

REGISTRY = CollectorRegistry()

# Population
USERS_TOTAL = Gauge(
    "kycai_users_total",
    "Total users per plan",
    ["plan"],
    registry=REGISTRY,
)
USERS_ACTIVE_7D = Gauge(
    "kycai_users_active_7d",
    "Users with last_seen_at within 7 days, per plan",
    ["plan"],
    registry=REGISTRY,
)
USERS_ACTIVE_30D = Gauge(
    "kycai_users_active_30d",
    "Users with last_seen_at within 30 days, per plan (MAU)",
    ["plan"],
    registry=REGISTRY,
)
USERS_NEW_24H = Gauge(
    "kycai_users_new_24h_total",
    "Users created within the last 24 hours",
    registry=REGISTRY,
)
USERS_NEW_7D = Gauge(
    "kycai_users_new_7d_total",
    "Users created within the last 7 days",
    registry=REGISTRY,
)
USERS_NEW_30D = Gauge(
    "kycai_users_new_30d_total",
    "Users created within the last 30 days",
    registry=REGISTRY,
)
USERS_PRO_RATIO = Gauge(
    "kycai_users_pro_ratio",
    "Fraction of users on a paid plan (pro + zeroclaw + enterprise) / total",
    registry=REGISTRY,
)

# Vault usage
VAULT_NOTES_ACTIVE = Gauge(
    "kycai_vault_notes_active_total",
    "Active (non-deleted) notes per plan",
    ["plan"],
    registry=REGISTRY,
)
VAULT_NOTES_DELETED_PENDING = Gauge(
    "kycai_vault_notes_soft_deleted_total",
    "Soft-deleted notes awaiting retention cleanup, per plan",
    ["plan"],
    registry=REGISTRY,
)
VAULT_NOTES_SIZE_BYTES = Gauge(
    "kycai_vault_notes_size_bytes",
    "Sum of size_bytes across active notes, per plan",
    ["plan"],
    registry=REGISTRY,
)
VAULT_USERS_WITH_NOTES = Gauge(
    "kycai_vault_users_with_notes_total",
    "Users with at least one active note, per plan",
    ["plan"],
    registry=REGISTRY,
)
VAULT_CHUNKS_TOTAL = Gauge(
    "kycai_vault_chunks_total",
    "Total note_chunks rows (embedded + pending + tombstoned)",
    registry=REGISTRY,
)
VAULT_CHUNKS_EMBEDDED = Gauge(
    "kycai_vault_chunks_embedded_total",
    "Chunks with a non-null embedding (indexed)",
    registry=REGISTRY,
)
VAULT_CHUNKS_PENDING = Gauge(
    "kycai_vault_chunks_pending_total",
    "Chunks with NULL embedding (indexer backlog)",
    registry=REGISTRY,
)

# Revenue
REVENUE_MONTHLY_USD = Gauge(
    "kycai_revenue_estimate_monthly_usd",
    "Crude monthly revenue estimate: sum(users_per_plan * monthly_price)",
    registry=REGISTRY,
)
REVENUE_MONTHLY_USD_PER_PLAN = Gauge(
    "kycai_revenue_estimate_monthly_usd_per_plan",
    "Monthly revenue component contributed by each plan",
    ["plan"],
    registry=REGISTRY,
)

# Exporter self-monitoring
SCRAPE_LAST_SUCCESS = Gauge(
    "kycai_exporter_last_success_timestamp",
    "Unix ts of the most recent successful scrape cycle",
    registry=REGISTRY,
)
SCRAPE_DURATION = Gauge(
    "kycai_exporter_scrape_duration_seconds",
    "Wall-clock duration of the most recent scrape cycle",
    registry=REGISTRY,
)
SCRAPE_ERRORS = Counter(
    "kycai_exporter_scrape_errors_total",
    "Scrape cycles that raised an exception",
    ["error_type"],
    registry=REGISTRY,
)


# ── Pure helpers (unit-testable without a DB) ─────────────────────────────────


def compute_revenue_estimate(
    plan_counts: Mapping[str, int],
    pricing: Mapping[str, float] = PRICING_USD_MONTHLY,
) -> dict[str, float]:
    """Return per-plan monthly revenue and a `_total` key with the sum."""
    out: dict[str, float] = {}
    total = 0.0
    for plan, count in plan_counts.items():
        price = float(pricing.get(plan, 0.0))
        value = price * int(count)
        out[plan] = value
        total += value
    out["_total"] = total
    return out


def compute_pro_ratio(plan_counts: Mapping[str, int]) -> float:
    """Return (paid_users / total_users) in [0, 1]. Zero when total is 0."""
    total = sum(int(v) for v in plan_counts.values())
    if total == 0:
        return 0.0
    paid = sum(int(v) for k, v in plan_counts.items() if k != "free")
    return paid / total


def zero_fill(counts: Mapping[str, int], keys: tuple[str, ...]) -> dict[str, int]:
    """Return {k: counts.get(k, 0)} so gauges don't emit NaN on missing plans."""
    return {k: int(counts.get(k, 0)) for k in keys}


# ── DB layer ──────────────────────────────────────────────────────────────────


async def _fetch_scalar_int(conn: asyncpg.Connection, sql: str) -> int:
    row = await conn.fetchrow(sql)
    if row is None or row[0] is None:
        return 0
    return int(row[0])


async def _fetch_plan_counts(conn: asyncpg.Connection, sql: str) -> dict[str, int]:
    rows = await conn.fetch(sql)
    return {r["plan"]: int(r["n"]) for r in rows}


async def scrape_once(pool: asyncpg.Pool) -> None:
    """Execute every read-only SQL, update gauges. Raises on DB error."""
    async with pool.acquire() as conn:
        # Force read-only — defence in depth against accidental DML.
        await conn.execute("SET TRANSACTION READ ONLY")

        users_by_plan = await _fetch_plan_counts(
            conn,
            "SELECT plan::text AS plan, COUNT(*)::bigint AS n FROM users GROUP BY plan",
        )
        active_7d = await _fetch_plan_counts(
            conn,
            """
            SELECT plan::text AS plan, COUNT(*)::bigint AS n
            FROM users
            WHERE last_seen_at >= NOW() - INTERVAL '7 days'
            GROUP BY plan
            """,
        )
        active_30d = await _fetch_plan_counts(
            conn,
            """
            SELECT plan::text AS plan, COUNT(*)::bigint AS n
            FROM users
            WHERE last_seen_at >= NOW() - INTERVAL '30 days'
            GROUP BY plan
            """,
        )

        new_24h = await _fetch_scalar_int(
            conn,
            "SELECT COUNT(*)::bigint FROM users WHERE created_at >= NOW() - INTERVAL '24 hours'",
        )
        new_7d = await _fetch_scalar_int(
            conn,
            "SELECT COUNT(*)::bigint FROM users WHERE created_at >= NOW() - INTERVAL '7 days'",
        )
        new_30d = await _fetch_scalar_int(
            conn,
            "SELECT COUNT(*)::bigint FROM users WHERE created_at >= NOW() - INTERVAL '30 days'",
        )

        notes_active = await _fetch_plan_counts(
            conn,
            """
            SELECT u.plan::text AS plan, COUNT(*)::bigint AS n
            FROM user_notes n
            JOIN users u ON u.id = n.user_id
            WHERE n.deleted_at IS NULL
            GROUP BY u.plan
            """,
        )
        notes_soft_deleted = await _fetch_plan_counts(
            conn,
            """
            SELECT u.plan::text AS plan, COUNT(*)::bigint AS n
            FROM user_notes n
            JOIN users u ON u.id = n.user_id
            WHERE n.deleted_at IS NOT NULL
            GROUP BY u.plan
            """,
        )
        notes_size_bytes = await _fetch_plan_counts(
            conn,
            """
            SELECT u.plan::text AS plan, COALESCE(SUM(n.size_bytes), 0)::bigint AS n
            FROM user_notes n
            JOIN users u ON u.id = n.user_id
            WHERE n.deleted_at IS NULL
            GROUP BY u.plan
            """,
        )
        users_with_notes = await _fetch_plan_counts(
            conn,
            """
            SELECT u.plan::text AS plan, COUNT(DISTINCT u.id)::bigint AS n
            FROM users u
            JOIN user_notes n ON n.user_id = u.id
            WHERE n.deleted_at IS NULL
            GROUP BY u.plan
            """,
        )

        chunks_total = await _fetch_scalar_int(
            conn, "SELECT COUNT(*)::bigint FROM note_chunks"
        )
        chunks_embedded = await _fetch_scalar_int(
            conn,
            "SELECT COUNT(*)::bigint FROM note_chunks WHERE embedding IS NOT NULL",
        )
        chunks_pending = await _fetch_scalar_int(
            conn,
            "SELECT COUNT(*)::bigint FROM note_chunks WHERE embedding IS NULL",
        )

    # Publish — zero-fill so disappearing label values reset to 0 cleanly.
    for plan, n in zero_fill(users_by_plan, KNOWN_PLANS).items():
        USERS_TOTAL.labels(plan=plan).set(n)
    for plan, n in zero_fill(active_7d, KNOWN_PLANS).items():
        USERS_ACTIVE_7D.labels(plan=plan).set(n)
    for plan, n in zero_fill(active_30d, KNOWN_PLANS).items():
        USERS_ACTIVE_30D.labels(plan=plan).set(n)

    USERS_NEW_24H.set(new_24h)
    USERS_NEW_7D.set(new_7d)
    USERS_NEW_30D.set(new_30d)
    USERS_PRO_RATIO.set(compute_pro_ratio(users_by_plan))

    for plan, n in zero_fill(notes_active, KNOWN_PLANS).items():
        VAULT_NOTES_ACTIVE.labels(plan=plan).set(n)
    for plan, n in zero_fill(notes_soft_deleted, KNOWN_PLANS).items():
        VAULT_NOTES_DELETED_PENDING.labels(plan=plan).set(n)
    for plan, n in zero_fill(notes_size_bytes, KNOWN_PLANS).items():
        VAULT_NOTES_SIZE_BYTES.labels(plan=plan).set(n)
    for plan, n in zero_fill(users_with_notes, KNOWN_PLANS).items():
        VAULT_USERS_WITH_NOTES.labels(plan=plan).set(n)

    VAULT_CHUNKS_TOTAL.set(chunks_total)
    VAULT_CHUNKS_EMBEDDED.set(chunks_embedded)
    VAULT_CHUNKS_PENDING.set(chunks_pending)

    revenue = compute_revenue_estimate(users_by_plan)
    REVENUE_MONTHLY_USD.set(revenue["_total"])
    for plan in KNOWN_PLANS:
        REVENUE_MONTHLY_USD_PER_PLAN.labels(plan=plan).set(revenue.get(plan, 0.0))


async def run_loop(pool: asyncpg.Pool, stop: asyncio.Event) -> None:
    """Scrape repeatedly every UPDATE_INTERVAL_SECONDS until *stop* is set."""
    while not stop.is_set():
        started = time.monotonic()
        try:
            await asyncio.wait_for(scrape_once(pool), timeout=QUERY_TIMEOUT_SECONDS * 4)
        except asyncio.TimeoutError:
            SCRAPE_ERRORS.labels(error_type="timeout").inc()
            logger.warning("Scrape timed out after %ss", QUERY_TIMEOUT_SECONDS * 4)
        except Exception as exc:  # pragma: no cover - defensive
            SCRAPE_ERRORS.labels(error_type=type(exc).__name__).inc()
            logger.exception("Scrape cycle failed: %s", exc)
        else:
            elapsed = time.monotonic() - started
            SCRAPE_DURATION.set(elapsed)
            SCRAPE_LAST_SUCCESS.set(time.time())
            logger.info("Scrape ok in %.3fs", elapsed)

        try:
            await asyncio.wait_for(stop.wait(), timeout=UPDATE_INTERVAL_SECONDS)
        except asyncio.TimeoutError:
            continue


async def main_async() -> int:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    # Normalise: asyncpg wants a sync-style URL
    sync_url = DATABASE_URL.replace("postgresql+asyncpg://", "postgresql://")

    logger.info(
        "Starting metrics exporter on :%d (interval=%ss, db=%s)",
        METRICS_PORT,
        UPDATE_INTERVAL_SECONDS,
        _redact(sync_url),
    )

    # Expose /metrics on :9201 — prometheus_client handles the HTTP server.
    start_http_server(METRICS_PORT, registry=REGISTRY)

    pool = await asyncpg.create_pool(
        sync_url,
        min_size=1,
        max_size=3,
        command_timeout=QUERY_TIMEOUT_SECONDS,
    )

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    try:
        await run_loop(pool, stop)
    finally:
        await pool.close()
        logger.info("Metrics exporter stopped")
    return 0


def _redact(url: str) -> str:
    """Strip the password component from a Postgres URL for log output."""
    if "@" not in url or "://" not in url:
        return url
    scheme, rest = url.split("://", 1)
    if "@" not in rest:
        return url
    creds, host = rest.split("@", 1)
    if ":" in creds:
        user, _pw = creds.split(":", 1)
        return f"{scheme}://{user}:***@{host}"
    return url


if __name__ == "__main__":
    sys.exit(asyncio.run(main_async()))
