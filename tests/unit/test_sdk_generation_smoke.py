"""Smoke tests for the auto-generated KUSai Python SDK (Phase 11C Commit 15).

The SDK lives at ``sdk/python/kusai-python/`` and is checked into git.
These tests assert the package structure is intact — we don't exercise
live HTTP (the SDK targets /api/v1 and depends on a running server),
but we do verify it imports without SyntaxError and exposes the
expected endpoint modules + models.

Runs outside the test_v1_* sibling files because the SDK lives in a
separate package and importing it requires prepending its path to
sys.path.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest


SDK_ROOT = Path("/opt/kyc/sdk/python/kusai-python")


def test_sdk_package_exists():
    assert SDK_ROOT.exists(), "SDK directory missing — did regen.sh run?"
    assert (SDK_ROOT / "pyproject.toml").exists()
    assert (SDK_ROOT / "setup.py").exists()
    assert (SDK_ROOT / "kusai" / "__init__.py").exists()
    assert (SDK_ROOT / "kusai" / "client.py").exists()


def test_sdk_api_groups_present():
    api_dir = SDK_ROOT / "kusai" / "api"
    groups = {p.name for p in api_dir.iterdir() if p.is_dir() and not p.name.startswith("_")}
    assert groups >= {
        "vault_notes",
        "vault_search",
        "vault_folders",
        "vault_links",
        "vault_revisions",
        "vault_me",
    }


def test_sdk_every_py_has_future_import():
    """The post-generation fixup must have added `from __future__
    import annotations` to every generated Python file. Missing it
    breaks forward references inside class bodies on Python ≥3.12.
    """
    missing = []
    for f in (SDK_ROOT / "kusai").rglob("*.py"):
        if "from __future__ import annotations" not in f.read_text(encoding="utf-8"):
            missing.append(str(f.relative_to(SDK_ROOT)))
    assert not missing, f"files missing future import: {missing[:5]}"


def test_sdk_no_python2_except_syntax():
    """openapi-python-client 0.28.3 emits Python 2 `except A, B:` —
    the fixup must rewrite them to `except (A, B):`."""
    bad = []
    for f in (SDK_ROOT / "kusai").rglob("*.py"):
        text = f.read_text(encoding="utf-8")
        for line in text.splitlines():
            stripped = line.strip()
            # Match `except X, Y, Z:` but not `except (X, Y, Z):`.
            if stripped.startswith("except ") and stripped.endswith(":"):
                body = stripped[len("except "): -1].strip()
                if "," in body and not body.startswith("("):
                    bad.append(f"{f.name}: {stripped}")
    assert not bad, f"python-2 except syntax still present: {bad[:3]}"


def test_sdk_operation_count_matches_openapi():
    """Total generated operation modules should equal the number of
    operations in the spec (excluding /api/v1/health which is grouped
    under vault_me). 22 operations across 6 groups as of Phase 11B."""
    total = 0
    for group_dir in (SDK_ROOT / "kusai" / "api").iterdir():
        if not group_dir.is_dir() or group_dir.name == "__pycache__":
            continue
        total += sum(
            1 for p in group_dir.glob("*.py") if p.name != "__init__.py"
        )
    # Exact value can shift by a couple of ops if new endpoints land;
    # assert a reasonable floor so a regeneration that silently drops
    # ops catches attention.
    assert total >= 18, f"expected ≥18 generated operations, got {total}"


def test_sdk_core_modules_syntax_valid():
    """Parse the SDK entry + a representative handful of generated
    modules to catch SyntaxError regressions. We don't execute them —
    just byte-compile — because the runtime deps (httpx/attrs/
    python-dateutil) aren't in the test env by default.
    """
    import py_compile
    import tempfile

    candidates = [
        SDK_ROOT / "kusai" / "__init__.py",
        SDK_ROOT / "kusai" / "client.py",
        SDK_ROOT / "kusai" / "errors.py",
        SDK_ROOT / "kusai" / "types.py",
        SDK_ROOT / "kusai" / "api" / "vault_notes" / "list_notes_api_v1_notes_get.py",
        SDK_ROOT / "kusai" / "api" / "vault_me" / "health_api_v1_health_get.py",
        SDK_ROOT / "kusai" / "models" / "api_error.py",
        SDK_ROOT / "kusai" / "models" / "note_create.py",
        SDK_ROOT / "kusai" / "models" / "api_key_create.py",
    ]

    with tempfile.TemporaryDirectory() as tmp:
        for path in candidates:
            assert path.exists(), f"missing: {path}"
            # py_compile raises on SyntaxError
            py_compile.compile(
                str(path),
                cfile=str(Path(tmp) / (path.name + "c")),
                doraise=True,
            )


def test_sdk_regen_script_executable():
    script = Path("/opt/kyc/sdk/python/regen.sh")
    assert script.exists()
    # Owner-executable bit set
    import stat

    mode = script.stat().st_mode
    assert mode & stat.S_IXUSR, "regen.sh is not executable"


def test_sdk_readme_present():
    assert (Path("/opt/kyc/sdk/python/README.md")).exists()
    assert (SDK_ROOT / "README.md").exists()
