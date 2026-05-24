"""Runtime migration checks: upgrade/downgrade + duration budget."""

from __future__ import annotations

import os
import subprocess
import sys
import time

MAX_MIGRATION_SECONDS = float(os.getenv("MIGRATION_MAX_SECONDS", "45"))
ALEMBIC_INI = "src/kycai/db/alembic/alembic.ini"


def _run(*args: str) -> None:
    proc = subprocess.run(["alembic", "-c", ALEMBIC_INI, *args], check=False, capture_output=True, text=True)
    if proc.returncode != 0:
        msg = proc.stderr.strip() or proc.stdout.strip() or f"alembic {' '.join(args)} failed"
        raise RuntimeError(msg)


def main() -> int:
    started = time.monotonic()
    _run("upgrade", "head")
    t_upgrade = time.monotonic() - started

    started = time.monotonic()
    _run("downgrade", "0001")
    t_downgrade = time.monotonic() - started

    started = time.monotonic()
    _run("upgrade", "head")
    t_reupgrade = time.monotonic() - started

    total = t_upgrade + t_downgrade + t_reupgrade
    if total > MAX_MIGRATION_SECONDS:
        raise RuntimeError(
            f"migration runtime budget exceeded: {total:.2f}s > {MAX_MIGRATION_SECONDS:.2f}s "
            f"(upgrade={t_upgrade:.2f}s downgrade={t_downgrade:.2f}s reupgrade={t_reupgrade:.2f}s)"
        )

    print(
        f"OK: migrations runtime check passed "
        f"(upgrade={t_upgrade:.2f}s downgrade={t_downgrade:.2f}s reupgrade={t_reupgrade:.2f}s total={total:.2f}s)"
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
