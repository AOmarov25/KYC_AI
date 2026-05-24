"""Phase 9B commit 7 — unit tests for backup job wrappers.

The subprocess runner is exercised end-to-end against scripted shell
commands (true/false/cat) so coverage includes exit-code handling,
structured logging of stdout, and metric emission — without relying on
the real backup scripts (which need docker).
"""
from __future__ import annotations

from pathlib import Path

import pytest

from kycai.jobs import backup as backup_mod
from kycai.jobs import scheduler as sched


@pytest.fixture(autouse=True)
def _reset_scheduler_between_tests():
    sched.reset_scheduler()
    yield
    sched.reset_scheduler()


# ── runner ────────────────────────────────────────────────────────────────────


async def test_run_script_returns_zero_on_success(tmp_path):
    script = tmp_path / "ok.sh"
    script.write_text("#!/usr/bin/env bash\necho 'done: /dev/null'\n")
    script.chmod(0o755)

    rc = await backup_mod._run_script(script, type_label="test_ok")
    assert rc == 0


async def test_run_script_captures_non_zero_exit(tmp_path):
    script = tmp_path / "fail.sh"
    script.write_text("#!/usr/bin/env bash\necho 'boom' >&2\nexit 3\n")
    script.chmod(0o755)

    rc = await backup_mod._run_script(script, type_label="test_fail")
    assert rc == 3


async def test_run_script_missing_returns_127():
    rc = await backup_mod._run_script(
        Path("/does/not/exist.sh"), type_label="test_missing"
    )
    assert rc == 127


async def test_run_script_sets_duration_and_timestamp_on_success(tmp_path):
    script = tmp_path / "ok.sh"
    script.write_text("#!/usr/bin/env bash\necho 'done: /dev/null'\n")
    script.chmod(0o755)

    label = "test_metrics_ok"
    await backup_mod._run_script(script, type_label=label)

    # Both gauges must be set after a successful run.
    duration = backup_mod.backup_duration_seconds.labels(type=label)._value.get()
    ts = backup_mod.backup_last_success_timestamp.labels(type=label)._value.get()
    assert duration >= 0.0
    assert ts > 0.0


async def test_run_script_increments_ok_counter(tmp_path):
    script = tmp_path / "ok.sh"
    script.write_text("#!/usr/bin/env bash\necho 'done: /dev/null'\n")
    script.chmod(0o755)

    label = "test_counter_ok"
    before = (
        backup_mod.backup_runs_total.labels(type=label, status="ok")._value.get()
    )
    await backup_mod._run_script(script, type_label=label)
    after = backup_mod.backup_runs_total.labels(type=label, status="ok")._value.get()
    assert after == before + 1


async def test_run_script_increments_error_counter_on_failure(tmp_path):
    script = tmp_path / "fail.sh"
    script.write_text("#!/usr/bin/env bash\nexit 1\n")
    script.chmod(0o755)

    label = "test_counter_err"
    before = (
        backup_mod.backup_runs_total.labels(type=label, status="error")._value.get()
    )
    await backup_mod._run_script(script, type_label=label)
    after = backup_mod.backup_runs_total.labels(type=label, status="error")._value.get()
    assert after == before + 1


async def test_run_script_sets_size_when_path_exists(tmp_path):
    size_file = tmp_path / "artifact.bin"
    size_file.write_bytes(b"x" * 1234)

    script = tmp_path / "ok.sh"
    script.write_text(f"#!/usr/bin/env bash\necho 'done: {size_file}'\n")
    script.chmod(0o755)

    label = "test_size_ok"
    await backup_mod._run_script(script, type_label=label)
    size = backup_mod.backup_size_bytes.labels(type=label)._value.get()
    assert size == 1234


# ── parse helper ─────────────────────────────────────────────────────────────


def test_parse_size_bytes_extracts_path():
    # Create a tiny file to size, then reference it in a mock last line.
    import tempfile

    with tempfile.NamedTemporaryFile(delete=False) as f:
        f.write(b"abc")
        path = f.name
    assert backup_mod._parse_size_bytes(f"[x] 00:00Z done: {path}") == 3


def test_parse_size_bytes_missing_path_returns_none():
    assert backup_mod._parse_size_bytes("nothing to see") is None


def test_parse_size_bytes_nonexistent_path_returns_none():
    assert backup_mod._parse_size_bytes("done: /does/not/exist") is None


# ── scheduler registration ───────────────────────────────────────────────────


def test_register_adds_both_backup_jobs_to_scheduler():
    sched.set_scheduler(sched.build_scheduler(None))
    backup_mod.register()
    scheduler = sched.get_scheduler()
    job_ids = {j.id for j in scheduler.get_jobs()}
    assert backup_mod.JOB_ID_POSTGRES in job_ids
    assert backup_mod.JOB_ID_VAULT in job_ids


def test_register_postgres_triggers_hourly():
    sched.set_scheduler(sched.build_scheduler(None))
    backup_mod.register()
    postgres_job = next(
        j
        for j in sched.get_scheduler().get_jobs()
        if j.id == backup_mod.JOB_ID_POSTGRES
    )
    # Cron fields expose themselves as strings; the minute constraint is :05.
    minute_field = next(
        f for f in postgres_job.trigger.fields if f.name == "minute"
    )
    assert "5" in str(minute_field)


def test_register_vault_triggers_daily_0230():
    sched.set_scheduler(sched.build_scheduler(None))
    backup_mod.register()
    vault_job = next(
        j for j in sched.get_scheduler().get_jobs() if j.id == backup_mod.JOB_ID_VAULT
    )
    fields = {f.name: str(f) for f in vault_job.trigger.fields}
    assert "2" in fields["hour"]
    assert "30" in fields["minute"]


def test_register_includes_verify_monthly_first_0400():
    sched.set_scheduler(sched.build_scheduler(None))
    backup_mod.register()
    ids = {j.id for j in sched.get_scheduler().get_jobs()}
    assert backup_mod.JOB_ID_VERIFY in ids
    verify_job = next(
        j for j in sched.get_scheduler().get_jobs() if j.id == backup_mod.JOB_ID_VERIFY
    )
    fields = {f.name: str(f) for f in verify_job.trigger.fields}
    # day=1, hour=4, minute=0 — check each field directly
    assert "1" in fields["day"]
    assert "4" in fields["hour"]
    assert "0" in fields["minute"]


# ── verify wrapper ───────────────────────────────────────────────────────────


async def test_run_backup_verify_sets_success_gauge_on_zero_exit(tmp_path, monkeypatch):
    ok = tmp_path / "ok_verify.sh"
    ok.write_text("#!/usr/bin/env bash\necho 'verification OK'\nexit 0\n")
    ok.chmod(0o755)
    monkeypatch.setattr(backup_mod, "_SCRIPT_VERIFY", ok)

    rc = await backup_mod.run_backup_verify()
    assert rc == 0
    assert backup_mod.backup_verify_success._value.get() == 1


async def test_run_backup_verify_sets_success_gauge_zero_on_failure(
    tmp_path, monkeypatch
):
    bad = tmp_path / "bad_verify.sh"
    bad.write_text("#!/usr/bin/env bash\nexit 4\n")
    bad.chmod(0o755)
    monkeypatch.setattr(backup_mod, "_SCRIPT_VERIFY", bad)

    rc = await backup_mod.run_backup_verify()
    assert rc == 4
    assert backup_mod.backup_verify_success._value.get() == 0


async def test_run_backup_verify_always_updates_last_run_timestamp(
    tmp_path, monkeypatch
):
    bad = tmp_path / "bad_verify.sh"
    bad.write_text("#!/usr/bin/env bash\nexit 3\n")
    bad.chmod(0o755)
    monkeypatch.setattr(backup_mod, "_SCRIPT_VERIFY", bad)

    before = backup_mod.backup_verify_last_run_timestamp._value.get()
    await backup_mod.run_backup_verify()
    after = backup_mod.backup_verify_last_run_timestamp._value.get()
    assert after > before
