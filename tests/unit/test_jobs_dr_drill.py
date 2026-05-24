"""Phase 9D — unit tests for the monthly DR drill APScheduler job.

Exercises the subprocess runner against scripted shells and verifies
metric emission + scheduler registration. The real ``dr_drill.sh``
script needs docker + a live Postgres, so it's never run from the test
suite — we patch ``_SCRIPT`` to point at a fake instead.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from kycai.jobs import dr_drill as drill_mod
from kycai.jobs import scheduler as sched


@pytest.fixture(autouse=True)
def _reset_scheduler_between_tests():
    sched.reset_scheduler()
    yield
    sched.reset_scheduler()


# ── subprocess runner ────────────────────────────────────────────────────────


async def test_run_drill_success_increments_ok_counter(tmp_path, monkeypatch):
    ok = tmp_path / "drill_ok.sh"
    ok.write_text("#!/usr/bin/env bash\necho 'drill PASSED'\nexit 0\n")
    ok.chmod(0o755)
    monkeypatch.setattr(drill_mod, "_SCRIPT", ok)

    label = "unit_ok"
    before = drill_mod.dr_drill_runs_total.labels(
        drill_type=label, status="ok"
    )._value.get()

    rc = await drill_mod._run_drill(label)

    after = drill_mod.dr_drill_runs_total.labels(
        drill_type=label, status="ok"
    )._value.get()
    assert rc == 0
    assert after == before + 1


async def test_run_drill_failure_increments_error_counter(tmp_path, monkeypatch):
    bad = tmp_path / "drill_fail.sh"
    bad.write_text("#!/usr/bin/env bash\necho 'boom' >&2\nexit 4\n")
    bad.chmod(0o755)
    monkeypatch.setattr(drill_mod, "_SCRIPT", bad)

    label = "unit_fail"
    before = drill_mod.dr_drill_runs_total.labels(
        drill_type=label, status="error"
    )._value.get()

    rc = await drill_mod._run_drill(label)

    after = drill_mod.dr_drill_runs_total.labels(
        drill_type=label, status="error"
    )._value.get()
    assert rc == 4
    assert after == before + 1


async def test_run_drill_sets_duration_and_timestamp_on_success(tmp_path, monkeypatch):
    ok = tmp_path / "drill_ok2.sh"
    ok.write_text("#!/usr/bin/env bash\nexit 0\n")
    ok.chmod(0o755)
    monkeypatch.setattr(drill_mod, "_SCRIPT", ok)

    label = "unit_metrics"
    await drill_mod._run_drill(label)

    duration = drill_mod.dr_drill_duration_seconds.labels(
        drill_type=label
    )._value.get()
    ts = drill_mod.dr_drill_last_success_timestamp.labels(
        drill_type=label
    )._value.get()
    assert duration >= 0.0
    assert ts > 0.0


async def test_run_drill_does_not_bump_success_timestamp_on_failure(
    tmp_path, monkeypatch
):
    bad = tmp_path / "drill_fail2.sh"
    bad.write_text("#!/usr/bin/env bash\nexit 2\n")
    bad.chmod(0o755)
    monkeypatch.setattr(drill_mod, "_SCRIPT", bad)

    label = "unit_fail_no_ts"
    # Observe pre-state so that even if another test set it earlier the
    # comparison remains valid.
    before = drill_mod.dr_drill_last_success_timestamp.labels(
        drill_type=label
    )._value.get()

    await drill_mod._run_drill(label)

    after = drill_mod.dr_drill_last_success_timestamp.labels(
        drill_type=label
    )._value.get()
    assert after == before


async def test_run_drill_missing_script_returns_127(monkeypatch):
    monkeypatch.setattr(drill_mod, "_SCRIPT", Path("/does/not/exist.sh"))

    label = "unit_missing"
    before = drill_mod.dr_drill_runs_total.labels(
        drill_type=label, status="missing_script"
    )._value.get()

    rc = await drill_mod._run_drill(label)

    after = drill_mod.dr_drill_runs_total.labels(
        drill_type=label, status="missing_script"
    )._value.get()
    assert rc == 127
    assert after == before + 1


# ── monthly entry point ──────────────────────────────────────────────────────


async def test_run_monthly_full_restore_dispatches_full_restore_label(
    tmp_path, monkeypatch
):
    """``run_monthly_full_restore`` must tag metrics as ``full_restore``."""
    ok = tmp_path / "ok_full_restore.sh"
    ok.write_text("#!/usr/bin/env bash\nexit 0\n")
    ok.chmod(0o755)
    monkeypatch.setattr(drill_mod, "_SCRIPT", ok)

    before = drill_mod.dr_drill_runs_total.labels(
        drill_type="full_restore", status="ok"
    )._value.get()

    rc = await drill_mod.run_monthly_full_restore()

    after = drill_mod.dr_drill_runs_total.labels(
        drill_type="full_restore", status="ok"
    )._value.get()
    assert rc == 0
    assert after == before + 1


# ── scheduler registration ───────────────────────────────────────────────────


def test_register_adds_monthly_drill_job():
    sched.set_scheduler(sched.build_scheduler(None))
    drill_mod.register()

    ids = {j.id for j in sched.get_scheduler().get_jobs()}
    assert drill_mod.JOB_ID_DRILL_MONTHLY in ids


def test_register_schedules_first_of_month_0430():
    sched.set_scheduler(sched.build_scheduler(None))
    drill_mod.register()

    job = next(
        j
        for j in sched.get_scheduler().get_jobs()
        if j.id == drill_mod.JOB_ID_DRILL_MONTHLY
    )
    fields = {f.name: str(f) for f in job.trigger.fields}
    assert "1" in fields["day"]
    assert "4" in fields["hour"]
    assert "30" in fields["minute"]


# ── register_all_jobs integration ────────────────────────────────────────────


def test_register_all_jobs_includes_dr_drill():
    sched.set_scheduler(sched.build_scheduler(None))
    total = sched.register_all_jobs()

    ids = {j.id for j in sched.get_scheduler().get_jobs()}
    assert drill_mod.JOB_ID_DRILL_MONTHLY in ids
    # Was 6 (retention + orphan + rag_reindex + postgres + vault + verify),
    # now 7 with the monthly drill.
    assert total == 11
