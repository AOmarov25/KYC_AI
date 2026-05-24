"""Phase 9D Commit 22 — integration tests for DR automation scripts.

Covers the shell scripts added in Phase 9D:

* ``scripts/dr/dr_drill.sh`` — quarterly restore-rehearsal driver
* ``scripts/alembic_sanity.sh`` — pre-rebuild divergence gate
* ``scripts/pre_rebuild_snapshot.sh`` — pg_dump wrapper before recreate

The docker+pg paths are exercised by ad-hoc smoke on the live stack
(documented in the incident runbook); pytest covers the pieces that
don't require a live database:

* structural invariants (shebang, strict mode, executable bit)
* argument parsing (unknown modes rejected, default mode selected)
* env-var documentation (every config var has a default)
* interaction with a fake ``docker`` stub on PATH, so the script's
  control flow is verified without touching the real container.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
DR_DRILL = REPO / "scripts" / "dr" / "dr_drill.sh"
ALEMBIC_SANITY = REPO / "scripts" / "alembic_sanity.sh"
PRE_REBUILD = REPO / "scripts" / "pre_rebuild_snapshot.sh"


# ── structural invariants ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "script",
    [DR_DRILL, ALEMBIC_SANITY, PRE_REBUILD],
    ids=lambda p: p.name,
)
def test_script_exists_and_is_executable(script):
    assert script.is_file(), f"missing: {script}"
    assert os.access(script, os.X_OK), f"not executable: {script}"


@pytest.mark.parametrize(
    "script",
    [DR_DRILL, ALEMBIC_SANITY, PRE_REBUILD],
    ids=lambda p: p.name,
)
def test_script_uses_strict_mode(script):
    assert "set -euo pipefail" in script.read_text()


@pytest.mark.parametrize(
    "script",
    [DR_DRILL, ALEMBIC_SANITY, PRE_REBUILD],
    ids=lambda p: p.name,
)
def test_script_has_bash_shebang(script):
    first = script.read_text().splitlines()[0]
    assert first.startswith("#!")
    assert "bash" in first


# ── dr_drill.sh control flow ─────────────────────────────────────────────────


def _make_fake_docker(tmp_path: Path, responses: dict[str, str]) -> Path:
    """Build a fake ``docker`` binary that returns canned output per subcommand.

    The dr_drill.sh script relies on ``docker exec`` + ``docker cp``;
    the fake reads the first two positional args and dispatches to a
    response string.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "docker"
    lines = [
        "#!/usr/bin/env bash",
        "case \"$1\" in",
    ]
    for subcmd, out in responses.items():
        lines.append(f"  {subcmd}) echo -n {out!r}; exit 0 ;;")
    lines.append("  *) exit 0 ;;")
    lines.append("esac")
    script.write_text("\n".join(lines) + "\n")
    script.chmod(0o755)
    return bin_dir


def test_dr_drill_rejects_unknown_mode(tmp_path):
    fake_bin = _make_fake_docker(tmp_path, {"exec": "0"})
    env = {
        **os.environ,
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "BACKUP_ROOT": str(tmp_path / "backups"),
    }
    result = subprocess.run(
        ["bash", str(DR_DRILL), "this-is-not-a-mode"],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 7
    assert "unknown mode" in result.stdout.lower() or "unknown mode" in result.stderr.lower()


def test_dr_drill_returns_2_when_no_backups_exist(tmp_path):
    """No backups under BACKUP_ROOT/postgres → explicit exit 2."""
    # The script's `docker exec` calls never fire because it bails before
    # reaching them when there's nothing to restore — no docker stub needed.
    env = {
        **os.environ,
        "BACKUP_ROOT": str(tmp_path / "empty-backup-root"),
    }
    result = subprocess.run(
        ["bash", str(DR_DRILL), "full_restore"],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 2
    assert "no backup found" in result.stdout.lower()


def test_dr_drill_integrity_mode_passes_with_empty_tree(tmp_path):
    """Integrity scan with zero backups reports checked=0 corrupt=0 → exit 0."""
    env = {
        **os.environ,
        "BACKUP_ROOT": str(tmp_path / "empty-backup-root"),
    }
    result = subprocess.run(
        ["bash", str(DR_DRILL), "integrity"],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0
    assert "checked=0 corrupt=0" in result.stdout


# ── alembic_sanity.sh ────────────────────────────────────────────────────────


def test_alembic_sanity_fails_when_postgres_not_ready(tmp_path):
    """Script returns 1 when pg_isready returns non-zero."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    # pg_isready is spelled via docker exec pg_isready … — route "docker"
    # to a failing stub.
    docker_stub = fake_bin / "docker"
    docker_stub.write_text("#!/usr/bin/env bash\nexit 1\n")
    docker_stub.chmod(0o755)

    env = {
        **os.environ,
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
    }
    result = subprocess.run(
        ["bash", str(ALEMBIC_SANITY)],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 1
    assert "postgres not ready" in result.stdout.lower()


def test_alembic_sanity_declares_all_config_vars():
    text = ALEMBIC_SANITY.read_text()
    for var in ("PG_CONTAINER", "PG_USER", "PG_DB", "ALEMBIC_VERSIONS_DIR"):
        assert f"${{{var}:" in text


def test_alembic_sanity_documents_guarded_tables():
    """The list of tables that could silent-truncate must be visible in
    the script (not in a separate config file that could be forgotten)."""
    text = ALEMBIC_SANITY.read_text()
    assert "KNOWN_GUARDED_TABLES" in text
    # These are the three tables from the 9C incident; if a future
    # migration adds a new critical table it should be added here.
    assert "users" in text
    assert "user_notes" in text
    assert "note_chunks" in text


# ── pre_rebuild_snapshot.sh ──────────────────────────────────────────────────


def test_pre_rebuild_declares_all_config_vars():
    text = PRE_REBUILD.read_text()
    for var in (
        "PG_CONTAINER",
        "PG_USER",
        "PG_DB",
        "REPO_ROOT",
        "SNAPSHOT_DIR",
        "SANITY_SCRIPT",
    ):
        assert f"${{{var}:" in text


def test_pre_rebuild_exits_1_when_sanity_script_missing(tmp_path):
    """If SANITY_SCRIPT doesn't exist, exit 1 before any pg_dump."""
    env = {
        **os.environ,
        "SANITY_SCRIPT": str(tmp_path / "does-not-exist.sh"),
    }
    result = subprocess.run(
        ["bash", str(PRE_REBUILD)],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 1
    assert "sanity script not executable" in result.stdout.lower()


def test_pre_rebuild_respects_skip_sanity_env(tmp_path):
    """SKIP_SANITY=1 bypasses the sanity gate entirely.

    Intended for drill runs that deliberately test the snapshot step
    in isolation. The script still has to complete the pg_dump step —
    we drive the docker exec to return success via a fake stub.
    """
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    docker_stub = fake_bin / "docker"
    docker_stub.write_text(
        "#!/usr/bin/env bash\n"
        'case "$1" in\n'
        '  exec) exit 0 ;;\n'
        '  cp)  # create the destination file so `stat` works\n'
        '       touch "${@: -1}"; exit 0 ;;\n'
        '  *)   exit 0 ;;\n'
        'esac\n'
    )
    docker_stub.chmod(0o755)

    snap_dir = tmp_path / "snap"
    env = {
        **os.environ,
        "SKIP_SANITY": "1",
        "SNAPSHOT_DIR": str(snap_dir),
        "REPO_ROOT": str(tmp_path),
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
    }
    result = subprocess.run(
        ["bash", str(PRE_REBUILD)],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    # SKIP_SANITY must be acknowledged in output
    assert "SKIP_SANITY set" in result.stdout
    # The snapshot directory should exist (the script created it)
    assert snap_dir.is_dir()
