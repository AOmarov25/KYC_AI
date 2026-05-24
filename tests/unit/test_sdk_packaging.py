"""SDK packaging sanity (Phase 11C Commit 16).

These tests verify the declared package metadata. They do NOT run
`python -m build` at test time (the wheel is built on demand by an
operator per PUBLISHING.md) — building inside pytest would add a
60+ second dependency-download step that's unnecessary for CI.
"""

from __future__ import annotations

from pathlib import Path


SDK_ROOT = Path("/opt/kyc/sdk/python/kusai-python")


def test_pyproject_toml_declares_version_and_metadata():
    try:
        import tomllib  # Py3.11+
    except ImportError:  # pragma: no cover
        import tomli as tomllib  # type: ignore[no-redef]

    data = tomllib.loads((SDK_ROOT / "pyproject.toml").read_text())
    project = data["project"]
    # Canonical metadata — if any of these drift we want to catch it.
    assert project["name"] == "kusai-python"
    assert project["version"] == "0.1.0"
    assert "KUSai" in project["description"]
    assert project["readme"] == "README.md"
    assert project["requires-python"] == ">=3.10, <4"
    # Runtime deps
    deps = " ".join(project["dependencies"])
    assert "httpx" in deps
    assert "attrs" in deps
    assert "python-dateutil" in deps

    # build-system present (PEP 517)
    assert "build-system" in data
    assert "setuptools" in data["build-system"]["requires"][0]


def test_init_version_matches_pyproject():
    import re

    init = (SDK_ROOT / "kusai" / "__init__.py").read_text()
    m = re.search(r'__version__\s*=\s*"([^"]+)"', init)
    assert m, "kusai/__init__.py is missing __version__"
    pyproject_version = "0.1.0"
    assert m.group(1) == pyproject_version, (
        f"kusai/__init__.py version {m.group(1)!r} != pyproject {pyproject_version!r}"
    )


def test_py_typed_marker_present():
    """PEP 561 — downstream type-checkers need py.typed to trust our hints."""
    assert (SDK_ROOT / "kusai" / "py.typed").exists()


def test_publishing_md_present_and_has_key_sections():
    doc = Path("/opt/kyc/sdk/python/PUBLISHING.md")
    assert doc.exists()
    text = doc.read_text()
    for section in (
        "Prerequisites",
        "Bump the version",
        "Build the artefacts",
        "Upload to the index",
        "Tag the release",
        "Rollback",
    ):
        assert section in text, f"PUBLISHING.md missing section: {section}"


def test_sdk_readme_quickstart_present():
    readme = (SDK_ROOT / "README.md").read_text()
    assert "## Quick start" in readme
    assert "AuthenticatedClient" in readme
    assert "ck_live_" in readme
    assert "list_notes_api_v1_notes_get" in readme


def test_setup_py_is_minimal_shim():
    """setup.py should just delegate to pyproject.toml, not redeclare
    metadata. If it grows a second source of truth we lose one."""
    content = (SDK_ROOT / "setup.py").read_text()
    assert "from setuptools import setup" in content
    assert "setup()" in content
    # No hard-coded version/name should be in setup.py.
    assert "version=" not in content
    assert "name=" not in content


def test_ruff_config_preserved():
    """The generator's ruff config was handy; verify we didn't nuke it
    while restructuring pyproject.toml."""
    try:
        import tomllib
    except ImportError:  # pragma: no cover
        import tomli as tomllib  # type: ignore[no-redef]

    data = tomllib.loads((SDK_ROOT / "pyproject.toml").read_text())
    assert data.get("tool", {}).get("ruff", {}).get("line-length") == 120
