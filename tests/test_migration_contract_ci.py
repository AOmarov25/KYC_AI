from __future__ import annotations

import subprocess


def test_migration_chain_contract_check_passes() -> None:
    proc = subprocess.run(
        ["python", "ci/check_migrations.py"], check=False, capture_output=True, text=True
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
