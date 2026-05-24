"""Backup scheduler jobs (Phase 9B commit 7).

Thin wrappers around the ``scripts/dr/backup_postgres.sh`` and
``scripts/dr/backup_vault.sh`` shell scripts. APScheduler invokes the
wrappers; they shell out to the scripts as subprocesses and emit
Prometheus counters / gauges so dashboards can alert on a stalled backup.

Shell is used (not Python pg_dump bindings) because:

* ``pg_dump`` only lives in the Postgres container — we already have to
  exec into it for the real dump. Duplicating that plumbing in Python is
  more surface area for bugs.
* Retention, tar, and rsync are native tooling. Re-implementing them in
  Python for no functional gain has been a source of drift in past
  projects.

Failures are isolated per-job: a crash in the Postgres backup must not
prevent the vault backup from running at its own schedule.
"""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path

import structlog
from apscheduler.triggers.cron import CronTrigger
from prometheus_client import Counter, Gauge

from kycai.jobs.scheduler import get_scheduler

logger = structlog.get_logger(__name__)

JOB_ID_POSTGRES = "backup_postgres_hourly"
JOB_ID_VAULT = "backup_vault_daily"
JOB_ID_VERIFY = "backup_verify_monthly"


_REPO_ROOT = Path(__file__).resolve().parents[3]
_SCRIPT_POSTGRES = _REPO_ROOT / "scripts" / "dr" / "backup_postgres.sh"
_SCRIPT_VAULT = _REPO_ROOT / "scripts" / "dr" / "backup_vault.sh"
_SCRIPT_VERIFY = _REPO_ROOT / "scripts" / "dr" / "backup_verify.sh"


# ── metrics ──────────────────────────────────────────────────────────────────

backup_runs_total = Counter(
    "kycai_backup_runs_total",
    "Scheduled backup job executions, by type and outcome status.",
    ["type", "status"],
)

backup_duration_seconds = Gauge(
    "kycai_backup_duration_seconds",
    "Wall-clock duration of the last successful backup run, by type.",
    ["type"],
)

backup_size_bytes = Gauge(
    "kycai_backup_size_bytes",
    "Size of the last produced backup artifact, by type.",
    ["type"],
)

backup_last_success_timestamp = Gauge(
    "kycai_backup_last_success_timestamp",
    "Unix timestamp of the last successful backup run, by type.",
    ["type"],
)

backup_verify_success = Gauge(
    "kycai_backup_verify_success",
    "1 if the latest monthly restore verification passed, 0 otherwise.",
)

backup_verify_last_run_timestamp = Gauge(
    "kycai_backup_verify_last_run_timestamp",
    "Unix timestamp of the last restore-verification run (success or failure).",
)


# ── shared runner ────────────────────────────────────────────────────────────


async def _run_script(script: Path, *, type_label: str) -> int:
    """Execute *script* as a subprocess. Return the exit code.

    Stdout/stderr are streamed into the structured log so the full run is
    visible in container logs + Loki. The script's own per-line prefix
    (``[backup_postgres]`` / ``[backup_vault]``) keeps grep-ability.
    """
    if not script.exists():
        logger.error("backup_script_missing", type=type_label, script=str(script))
        backup_runs_total.labels(type=type_label, status="missing_script").inc()
        return 127

    start = time.monotonic()
    proc = await asyncio.create_subprocess_exec(
        "bash",
        str(script),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    assert proc.stdout is not None
    last_line = ""
    async for line_bytes in proc.stdout:
        line = line_bytes.decode("utf-8", errors="replace").rstrip()
        if line:
            last_line = line
            logger.info("backup_subprocess", type=type_label, line=line)

    rc = await proc.wait()
    duration = time.monotonic() - start

    if rc == 0:
        backup_runs_total.labels(type=type_label, status="ok").inc()
        backup_duration_seconds.labels(type=type_label).set(duration)
        backup_last_success_timestamp.labels(type=type_label).set(time.time())
        size = _parse_size_bytes(last_line)
        if size is not None:
            backup_size_bytes.labels(type=type_label).set(size)
        logger.info(
            "backup_completed", type=type_label, duration_s=duration, rc=rc
        )
    else:
        backup_runs_total.labels(type=type_label, status="error").inc()
        logger.warning(
            "backup_failed", type=type_label, duration_s=duration, rc=rc
        )
    return rc


def _parse_size_bytes(last_line: str) -> int | None:
    """Extract the byte size from the last produced path, if accessible.

    The scripts end with ``done: <path>``; ``stat`` is still the source of
    truth in case the script formatted the size line differently.
    """
    marker = "done: "
    idx = last_line.find(marker)
    if idx < 0:
        return None
    path = last_line[idx + len(marker) :].strip()
    try:
        return os.path.getsize(path)
    except OSError:
        return None


# ── entry points ────────────────────────────────────────────────────────────


async def run_postgres_backup() -> int:
    return await _run_script(_SCRIPT_POSTGRES, type_label="postgres")


async def run_vault_backup() -> int:
    return await _run_script(_SCRIPT_VAULT, type_label="vault")


async def run_backup_verify() -> int:
    rc = await _run_script(_SCRIPT_VERIFY, type_label="verify")
    backup_verify_last_run_timestamp.set(time.time())
    backup_verify_success.set(1 if rc == 0 else 0)
    return rc


# ── registration ────────────────────────────────────────────────────────────


def register() -> None:
    """Register both backup jobs on the global scheduler."""
    scheduler = get_scheduler()

    # Hourly Postgres backup — run at :05 so it doesn't collide with
    # the top-of-hour Prometheus scrape burst.
    scheduler.add_job(
        run_postgres_backup,
        trigger=CronTrigger(minute=5),
        id=JOB_ID_POSTGRES,
        replace_existing=True,
    )
    logger.info("backup_postgres_registered", schedule="hourly :05 UTC")

    # Daily vault tarball — 02:30 UTC, 30 min after the DB's daily
    # promotion window so storage I/O doesn't overlap.
    scheduler.add_job(
        run_vault_backup,
        trigger=CronTrigger(hour=2, minute=30),
        id=JOB_ID_VAULT,
        replace_existing=True,
    )
    logger.info("backup_vault_registered", schedule="daily 02:30 UTC")

    # Monthly restore drill — 04:00 UTC on the 1st, well after the daily
    # promotion so the freshest daily dump is the one being verified.
    scheduler.add_job(
        run_backup_verify,
        trigger=CronTrigger(day=1, hour=4, minute=0),
        id=JOB_ID_VERIFY,
        replace_existing=True,
    )
    logger.info("backup_verify_registered", schedule="monthly 1st 04:00 UTC")
