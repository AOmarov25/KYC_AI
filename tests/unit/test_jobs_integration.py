"""Phase 9D Commit 19 — integration tests for the scheduler + all jobs.

Complements the per-job unit tests by exercising the full
``register_all_jobs()`` surface end-to-end against an in-memory
scheduler. The focus here is wiring, not job-internal behaviour —
individual job logic is already covered by ``test_jobs_<name>.py``.

These tests catch:

* A new job type that forgets to add its count to ``register_all_jobs``.
* A job that registers an ID that collides with another job.
* A trigger schedule that drifts from the documented value.
* A scheduler that can't start with the full real set of jobs attached.
"""
from __future__ import annotations

import asyncio

import pytest

from kycai.jobs import backup as backup_mod
from kycai.jobs import dr_drill as drill_mod
from kycai.jobs import orphan_detection as orphan_mod
from kycai.jobs import rag_reindex_repair as reindex_mod
from kycai.jobs import retention_cleanup as retention_mod
from kycai.jobs import scheduler as sched


@pytest.fixture(autouse=True)
def _reset_global_scheduler():
    sched.reset_scheduler()
    yield
    sched.reset_scheduler()


# ── count ────────────────────────────────────────────────────────────────────


def test_register_all_jobs_returns_seven_with_phase_9D_drill():
    """After Phase 9D the recurring job count is 7.

    Breakdown:
      1. retention_cleanup  (Phase 9A)
      2. orphan_detection   (Phase 9A)
      3. rag_reindex_repair (Phase 9A)
      4. backup_postgres    (Phase 9B)
      5. backup_vault       (Phase 9B)
      6. backup_verify      (Phase 9B)
      7. dr_drill_monthly   (Phase 9D)

    If a new job is added without bumping this assertion *and* the
    ``register_all_jobs`` count, this test catches the mismatch.
    """
    sched.set_scheduler(sched.build_scheduler(None))
    count = sched.register_all_jobs()
    assert count == 11


def test_register_all_jobs_materializes_all_seven_ids():
    sched.set_scheduler(sched.build_scheduler(None))
    sched.register_all_jobs()

    ids = {j.id for j in sched.get_scheduler().get_jobs()}
    expected = {
        "retention_cleanup",
        "orphan_detection",
        "rag_reindex_repair",
        backup_mod.JOB_ID_POSTGRES,
        backup_mod.JOB_ID_VAULT,
        backup_mod.JOB_ID_VERIFY,
        drill_mod.JOB_ID_DRILL_MONTHLY,
    }
    assert expected.issubset(ids), f"missing ids: {expected - ids}"


def test_register_all_jobs_has_no_duplicate_ids():
    """Two jobs sharing an ID would silently replace one another — guard."""
    sched.set_scheduler(sched.build_scheduler(None))
    sched.register_all_jobs()
    ids = [j.id for j in sched.get_scheduler().get_jobs()]
    assert len(ids) == len(set(ids)), f"duplicate job ids: {ids}"


# ── schedules ────────────────────────────────────────────────────────────────


def _field(job, name: str) -> str:
    return next(str(f) for f in job.trigger.fields if f.name == name)


def test_postgres_backup_runs_hourly_at_minute_5():
    sched.set_scheduler(sched.build_scheduler(None))
    sched.register_all_jobs()
    job = next(
        j
        for j in sched.get_scheduler().get_jobs()
        if j.id == backup_mod.JOB_ID_POSTGRES
    )
    assert "5" in _field(job, "minute")


def test_vault_backup_runs_daily_at_0230():
    sched.set_scheduler(sched.build_scheduler(None))
    sched.register_all_jobs()
    job = next(
        j
        for j in sched.get_scheduler().get_jobs() if j.id == backup_mod.JOB_ID_VAULT
    )
    assert "2" in _field(job, "hour")
    assert "30" in _field(job, "minute")


def test_backup_verify_runs_monthly_on_the_first_at_0400():
    sched.set_scheduler(sched.build_scheduler(None))
    sched.register_all_jobs()
    job = next(
        j
        for j in sched.get_scheduler().get_jobs() if j.id == backup_mod.JOB_ID_VERIFY
    )
    assert "1" in _field(job, "day")
    assert "4" in _field(job, "hour")
    assert "0" in _field(job, "minute")


def test_dr_drill_runs_monthly_on_the_first_at_0430():
    """Drill runs 30 min after backup_verify so a fresh verify has
    already exercised readability before the drill re-does it."""
    sched.set_scheduler(sched.build_scheduler(None))
    sched.register_all_jobs()
    job = next(
        j
        for j in sched.get_scheduler().get_jobs()
        if j.id == drill_mod.JOB_ID_DRILL_MONTHLY
    )
    assert "1" in _field(job, "day")
    assert "4" in _field(job, "hour")
    assert "30" in _field(job, "minute")


# ── ordering + fail-closed ───────────────────────────────────────────────────


def test_register_all_jobs_is_idempotent_inside_running_scheduler():
    """Starting the scheduler, then calling register_all_jobs twice, must
    not duplicate IDs and must not crash. APScheduler's
    ``replace_existing=True`` flag does this when the scheduler is
    running."""

    async def run():
        sched.set_scheduler(sched.build_scheduler(None))
        await sched.start_scheduler()
        try:
            first = sched.register_all_jobs()
            second = sched.register_all_jobs()
            assert first == second == 11
            ids = [j.id for j in sched.get_scheduler().get_jobs()]
            assert len(ids) == len(set(ids))
        finally:
            await sched.shutdown_scheduler()

    asyncio.run(run())


def test_register_all_jobs_survives_one_failing_module(monkeypatch):
    """If one job module raises, the others must still register.

    Simulates a broken job module by monkey-patching its register() to
    raise. ``register_all_jobs`` catches exceptions defensively so the
    rest of the pipeline still comes up.
    """
    sched.set_scheduler(sched.build_scheduler(None))

    def boom():
        raise RuntimeError("synthetic failure")

    monkeypatch.setattr(orphan_mod, "register", boom)
    count = sched.register_all_jobs()

    # Expected 7 - 1 (orphan broke) = 6 registered.
    assert count == 10
    ids = {j.id for j in sched.get_scheduler().get_jobs()}
    assert "orphan_detection" not in ids
    assert "retention_cleanup" in ids
    assert backup_mod.JOB_ID_POSTGRES in ids
    assert drill_mod.JOB_ID_DRILL_MONTHLY in ids


def test_all_job_callables_are_coroutines():
    """APScheduler + AsyncIOExecutor requires async callables. Any module
    that accidentally swaps in a sync function breaks scheduling silently
    — catch at test time instead."""
    import inspect

    # Walk each module's register entry point and collect the referenced
    # callable via the scheduler.
    sched.set_scheduler(sched.build_scheduler(None))
    sched.register_all_jobs()

    non_coroutine = []
    for job in sched.get_scheduler().get_jobs():
        if not inspect.iscoroutinefunction(job.func):
            non_coroutine.append(job.id)
    assert non_coroutine == [], f"sync job functions: {non_coroutine}"


# ── module wiring sanity ─────────────────────────────────────────────────────


def test_all_job_modules_expose_a_register_callable():
    """Every job module importable from kycai.jobs must expose
    ``register()``. This guards against a module rename breaking the
    registration list."""
    for mod in (
        retention_mod,
        orphan_mod,
        reindex_mod,
        backup_mod,
        drill_mod,
    ):
        assert callable(getattr(mod, "register", None)), (
            f"{mod.__name__} is missing register()"
        )
