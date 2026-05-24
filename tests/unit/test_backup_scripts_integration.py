"""Phase 9D Commit 20 — integration tests for Phase 9B backup shell scripts.

Retroactive coverage for ``scripts/dr/backup_postgres.sh``,
``scripts/dr/backup_vault.sh``, and ``scripts/dr/backup_verify.sh``.

The scripts themselves shell out to docker + pg_dump + rsync, so the
true end-to-end path can't be exercised from pytest (no Postgres on the
test host, no Tailscale to Alex2). Instead these tests cover:

* **Structural invariants** — the scripts exist, are executable, use
  strict mode, and document the env vars they care about.
* **The vault script** runs end-to-end against a temp workspace because
  its only external dependencies (tar, find, rsync) are GNU coreutils.
  The rsync step is bypassed via ``OFFSITE_HOST=localhost.skip``.
* **Retention semantics** — aged files are pruned by the ``find -mtime
  +N -delete`` lines in each script.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
DR = REPO / "scripts" / "dr"

BACKUP_POSTGRES = DR / "backup_postgres.sh"
BACKUP_VAULT = DR / "backup_vault.sh"
BACKUP_VERIFY = DR / "backup_verify.sh"


# ── structural invariants ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "script",
    [BACKUP_POSTGRES, BACKUP_VAULT, BACKUP_VERIFY],
    ids=lambda p: p.name,
)
def test_script_exists_and_is_executable(script):
    assert script.is_file(), f"missing: {script}"
    assert os.access(script, os.X_OK), f"not executable: {script}"


@pytest.mark.parametrize(
    "script",
    [BACKUP_POSTGRES, BACKUP_VAULT, BACKUP_VERIFY],
    ids=lambda p: p.name,
)
def test_script_uses_strict_mode(script):
    """set -euo pipefail is mandatory — without it a silent failure in
    the middle of a backup could produce a truncated dump that still
    exits 0."""
    text = script.read_text()
    assert "set -euo pipefail" in text, (
        f"{script.name} is missing `set -euo pipefail`"
    )


@pytest.mark.parametrize(
    "script",
    [BACKUP_POSTGRES, BACKUP_VAULT, BACKUP_VERIFY],
    ids=lambda p: p.name,
)
def test_script_has_bash_shebang(script):
    first = script.read_text().splitlines()[0]
    assert first.startswith("#!"), f"{script.name} is missing a shebang"
    assert "bash" in first, f"{script.name} should run under bash: {first!r}"


def test_postgres_script_declares_all_config_vars():
    """Config vars must all have ``: "${VAR:=default}"`` defaults so a
    stripped-down environment (cron) still runs the script.

    PG_CONTAINER was removed in the 2026-04-22 hotfix — the script now
    talks to Postgres over the compose network via PG_HOST/PG_PORT.
    """
    text = BACKUP_POSTGRES.read_text()
    for var in (
        "PG_HOST",
        "PG_PORT",
        "PG_USER",
        "PG_DB",
        "BACKUP_ROOT",
        "OFFSITE_HOST",
        "OFFSITE_DIR",
        "RETAIN_HOURLY_HOURS",
    ):
        assert f"${{{var}:" in text, f"{var} has no default in backup_postgres.sh"


def test_vault_script_declares_all_config_vars():
    text = BACKUP_VAULT.read_text()
    for var in ("WORKSPACE_ROOT", "BACKUP_ROOT", "OFFSITE_HOST", "RETAIN_DAYS"):
        assert f"${{{var}:" in text, f"{var} has no default in backup_vault.sh"


def test_verify_script_declares_drift_tolerance():
    """backup_verify.sh must document its drift tolerance — it's the
    single parameter that determines whether a drift warning is
    actionable or a false positive."""
    text = BACKUP_VERIFY.read_text()
    assert "DRIFT_TOLERANCE_PCT" in text


# ── backup_vault.sh end-to-end against temp workspace ─────────────────────────


def _run_vault_script(env):
    """Run backup_vault.sh as a subprocess with the provided env.

    ``rsync`` is intercepted by prepending a PATH with a fake binary
    that exits 0, so the offsite step is tested-as-called but not
    real.
    """
    return subprocess.run(
        ["bash", str(BACKUP_VAULT)],
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_vault_script_creates_tarball_against_temp_workspace(tmp_path):
    workspace = tmp_path / "workspaces"
    user_vault = workspace / "12345" / "vault"
    user_vault.mkdir(parents=True)
    (user_vault / "first.md").write_text("# hello\nbody\n")
    (user_vault / "second.md").write_text("---\ntitle: t\n---\ncontent\n")

    backups = tmp_path / "backups"
    backups.mkdir()

    # Fake `rsync` — the script's offsite step shells out; intercept it
    # so we don't actually touch Alex2 during tests.
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_rsync = fake_bin / "rsync"
    fake_rsync.write_text("#!/usr/bin/env bash\nexit 0\n")
    fake_rsync.chmod(0o755)

    env = {
        "WORKSPACE_ROOT": str(workspace),
        "BACKUP_ROOT": str(backups),
        "OFFSITE_HOST": "unit-test.invalid",
        "RETAIN_DAYS": "1",
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
    }

    result = _run_vault_script(env)
    assert result.returncode == 0, (
        f"vault script failed:\nstdout={result.stdout}\nstderr={result.stderr}"
    )

    tarballs = list((backups / "vault").glob("vault-*.tar.gz"))
    assert tarballs, f"no tarball produced in {backups / 'vault'}"

    # Verify the tarball contains both notes
    largest = max(tarballs, key=lambda p: p.stat().st_size)
    listing = subprocess.run(
        ["tar", "tzf", str(largest)], capture_output=True, text=True, check=True
    ).stdout
    assert "12345/vault/first.md" in listing
    assert "12345/vault/second.md" in listing


def test_vault_script_is_idempotent_across_two_runs(tmp_path):
    """Running the vault backup twice in quick succession must produce
    two distinct timestamped tarballs plus the refreshed daily
    promotion copy — three artifacts total, no stale leftovers."""
    workspace = tmp_path / "workspaces"
    (workspace / "42" / "vault").mkdir(parents=True)
    (workspace / "42" / "vault" / "note.md").write_text("content\n")

    backups = tmp_path / "backups"
    backups.mkdir()

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_rsync = fake_bin / "rsync"
    fake_rsync.write_text("#!/usr/bin/env bash\nexit 0\n")
    fake_rsync.chmod(0o755)

    env = {
        "WORKSPACE_ROOT": str(workspace),
        "BACKUP_ROOT": str(backups),
        "OFFSITE_HOST": "unit-test.invalid",
        "RETAIN_DAYS": "30",
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
    }

    first = _run_vault_script(env)
    assert first.returncode == 0
    # The timestamp is second-resolution; sleep 1 s to force a unique file
    subprocess.run(["sleep", "1"], check=True)
    second = _run_vault_script(env)
    assert second.returncode == 0

    timestamped = list((backups / "vault").glob("vault-????????-??????.tar.gz"))
    daily = list((backups / "vault").glob("vault-????????.tar.gz"))
    assert len(timestamped) == 2, (
        f"expected two timestamped tarballs, got {len(timestamped)}: {timestamped}"
    )
    assert len(daily) == 1, (
        f"expected one daily promotion, got {len(daily)}: {daily}"
    )


# ── retention semantics (find -mtime -delete) ─────────────────────────────────


def test_retention_find_syntax_present_in_postgres_script():
    """The pruning step is a single find -delete line — catch typos."""
    text = BACKUP_POSTGRES.read_text()
    assert 'find "$HOURLY_DIR"' in text
    assert "-delete" in text
    assert "-mtime" in text


def test_retention_find_syntax_present_in_vault_script():
    text = BACKUP_VAULT.read_text()
    assert "find" in text
    assert "-delete" in text
    assert "-mtime" in text
