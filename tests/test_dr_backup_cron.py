from __future__ import annotations

import os
import subprocess
from pathlib import Path


def test_backup_cron_run_once_dry_run(tmp_path: Path) -> None:
    script = Path("scripts/dr/backup_cron.sh")
    env = os.environ.copy()
    env.update(
        {
            "DRY_RUN": "1",
            "RUN_ONCE": "1",
            "BACKUP_DIR": str(tmp_path / "backups"),
            "BACKUP_INTERVAL_S": "1",
        }
    )

    result = subprocess.run(
        ["bash", str(script)],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )

    assert result.returncode == 0
    assert "starting scheduled backup" in result.stdout
    assert "scheduled backup finished" in result.stdout
    assert (tmp_path / "backups" / "postgres").exists()
    assert (tmp_path / "backups" / "redis").exists()
    assert (tmp_path / "backups" / "vault").exists()
