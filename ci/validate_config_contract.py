"""Validate configuration contracts for release-related compose files."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

DEFAULT_CONTRACT = Path("ci/config_contract.json")


def _validate_file(path: Path, critical_keys: list[str], forbid_implicit_defaults: bool) -> list[str]:
    if not path.exists():
        return [f"file not found: {path}"]

    text = path.read_text(encoding="utf-8")
    violations: list[str] = []

    if not forbid_implicit_defaults:
        return violations

    for key in critical_keys:
        pat = re.compile(rf"{re.escape(key)}\s*:\s*[\"']?\$\{{[^}}]*:-")
        if pat.search(text):
            violations.append(f"{path}: {key} uses implicit default")

    return violations


def main() -> int:
    contract_path = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_CONTRACT
    contract = json.loads(contract_path.read_text(encoding="utf-8"))
    files = contract.get("files", {})

    violations: list[str] = []
    for rel, cfg in files.items():
        path = Path(rel)
        violations.extend(
            _validate_file(
                path,
                critical_keys=list(cfg.get("critical_keys", [])),
                forbid_implicit_defaults=bool(cfg.get("forbid_implicit_defaults", False)),
            )
        )

    if violations:
        for v in violations:
            print(f"ERROR: {v}")
        return 1

    checked = ", ".join(files.keys())
    print(f"OK: config contract validated for {checked}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
