#!/usr/bin/env python3
"""Validate that requirements files are synchronized with pyproject metadata."""

from __future__ import annotations

import re
import sys
from pathlib import Path

try:  # py311+
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - py310 fallback
    import tomli as tomllib

_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+")


def _normalize_name(raw: str) -> str:
    raw = raw.strip()
    if not raw or raw.startswith("#"):
        return ""
    match = _NAME_RE.match(raw)
    if not match:
        return ""
    return match.group(0).lower().replace("_", "-")


def _read_req_names(path: Path) -> set[str]:
    names: set[str] = set()
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or line.startswith("-r "):
            continue
        name = _normalize_name(line)
        if name:
            names.add(name)
    return names


def _read_pyproject_deps(pyproject: dict) -> set[str]:
    deps = pyproject["project"].get("dependencies", [])
    return {_normalize_name(dep) for dep in deps if _normalize_name(dep)}


def _read_pyproject_dev_deps(pyproject: dict) -> set[str]:
    deps = pyproject["project"].get("optional-dependencies", {}).get("dev", [])
    return {_normalize_name(dep) for dep in deps if _normalize_name(dep)}


def _fail(msg: str) -> None:
    print(f"[requirements-sync] {msg}")
    sys.exit(1)


def main() -> None:
    pyproject_path = Path("pyproject.toml")
    req_path = Path("requirements.txt")
    req_dev_path = Path("requirements-dev.txt")

    pyproject = tomllib.loads(pyproject_path.read_text())
    runtime_expected = _read_pyproject_deps(pyproject)
    runtime_actual = _read_req_names(req_path)

    missing_runtime = sorted(runtime_expected - runtime_actual)
    extra_runtime = sorted(runtime_actual - runtime_expected)

    if missing_runtime or extra_runtime:
        _fail(
            "runtime mismatch: "
            f"missing={missing_runtime or '[]'} extra={extra_runtime or '[]'}"
        )

    dev_text = req_dev_path.read_text()
    if "-r requirements.txt" not in dev_text:
        _fail("requirements-dev.txt must include '-r requirements.txt'")

    dev_expected = _read_pyproject_dev_deps(pyproject)
    dev_actual = _read_req_names(req_dev_path)
    missing_dev = sorted(dev_expected - dev_actual - runtime_actual)
    extra_dev = sorted(dev_actual - dev_expected)
    if missing_dev or extra_dev:
        _fail(
            "dev mismatch: "
            f"missing={missing_dev or '[]'} extra={extra_dev or '[]'}"
        )

    print("[requirements-sync] OK")


if __name__ == "__main__":
    main()
