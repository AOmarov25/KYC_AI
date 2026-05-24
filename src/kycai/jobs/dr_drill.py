"""Monthly disaster-recovery drill (Phase 9D).

Exercises the db-restore Mode B procedure against a throwaway database
so drift between the runbook and real recovery is caught on a schedule
instead of during an incident. Shells out to
``scripts/dr/dr_drill.sh`` — the shell script is the source of truth so
the same command can be run by a human operator ad hoc.

Metrics published on the in-process registry:

* ``kycai_dr_drill_runs_total{drill_type, status}``
* ``kycai_dr_drill_duration_seconds{drill_type}``
* ``kycai_dr_drill_last_success_timestamp{drill_type}``
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import structlog
from apscheduler.triggers.cron import CronTrigger
from prometheus_client import Counter, Gauge

from kycai.jobs.scheduler import get_scheduler

logger = structlog.get_logger(__name__)

JOB_ID_DRILL_MONTHLY = "dr_drill_monthly"

_REPO_ROOT = Path(__file__).resolve().parents[3]
_SCRIPT = _REPO_ROOT / "scripts" / "dr" / "dr_drill.sh"


# ── metrics ──────────────────────────────────────────────────────────────────

dr_drill_runs_total = Counter(
    "kycai_dr_drill_runs_total",
    "Disaster-recovery drill executions, by drill type and outcome.",
    ["drill_type", "status"],
)

dr_drill_duration_seconds = Gauge(
    "kycai_dr_drill_duration_seconds",
    "Wall-clock duration of the last drill run, by drill type.",
    ["drill_type"],
)

dr_drill_last_success_timestamp = Gauge(
    "kycai_dr_drill_last_success_timestamp",
    "Unix timestamp of the last successful drill run, by drill type.",
    ["drill_type"],
)


async def _run_drill(drill_type: str) -> int:
    """Execute the drill subprocess and emit metrics from the result.

    Failures are isolated: a non-zero exit code increments the error
    counter but never raises, so APScheduler records the run as a
    completed job. The alert `DRDrillFailed` fires on the ratio of
    error / ok in the counter, which is robust against the scheduler
    not re-triggering on exception.
    """
    if not _SCRIPT.exists():
        logger.error("dr_drill_script_missing", script=str(_SCRIPT))
        dr_drill_runs_total.labels(drill_type=drill_type, status="missing_script").inc()
        return 127

    start = time.monotonic()
    proc = await asyncio.create_subprocess_exec(
        "bash",
        str(_SCRIPT),
        drill_type,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    assert proc.stdout is not None
    async for line_bytes in proc.stdout:
        line = line_bytes.decode("utf-8", errors="replace").rstrip()
        if line:
            logger.info("dr_drill_subprocess", drill_type=drill_type, line=line)

    rc = await proc.wait()
    duration = time.monotonic() - start
    dr_drill_duration_seconds.labels(drill_type=drill_type).set(duration)

    if rc == 0:
        dr_drill_runs_total.labels(drill_type=drill_type, status="ok").inc()
        dr_drill_last_success_timestamp.labels(drill_type=drill_type).set(time.time())
        logger.info("dr_drill_completed", drill_type=drill_type, duration_s=duration)
    else:
        dr_drill_runs_total.labels(drill_type=drill_type, status="error").inc()
        logger.warning(
            "dr_drill_failed", drill_type=drill_type, duration_s=duration, rc=rc
        )
    return rc


async def run_monthly_full_restore() -> int:
    """Monthly APScheduler entry point — exercise the full-restore path."""
    return await _run_drill("full_restore")


def register() -> None:
    """Register the monthly drill on the global scheduler.

    Schedule: 1st of each month at 04:30 UTC, 30 minutes after the
    monthly ``backup_verify`` run so a clean verify pass has already
    confirmed the backup's readability before the drill re-exercises it.
    """
    scheduler = get_scheduler()

    scheduler.add_job(
        run_monthly_full_restore,
        trigger=CronTrigger(day=1, hour=4, minute=30),
        id=JOB_ID_DRILL_MONTHLY,
        replace_existing=True,
    )
    logger.info("dr_drill_monthly_registered", schedule="monthly 1st 04:30 UTC")
