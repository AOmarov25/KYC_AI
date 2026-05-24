"""Workspace security tests — path traversal, symlinks, invalid inputs."""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import pytest

from kycai.workspace import (
    InvalidUserIdError,
    PathTraversalError,
    SymlinkEscapeError,
    WorkspaceError,
    WorkspaceManager,
)

TID = 123_456_789


# ── helpers ───────────────────────────────────────────────────────────────────


def _can_create_symlinks() -> bool:
    """Return True when the process can create symlinks (fails on restricted Windows)."""
    try:
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "src"
            src.mkdir()
            lnk = Path(td) / "lnk"
            lnk.symlink_to(src)
        return True
    except OSError, NotImplementedError:
        return False


_SYMLINKS_AVAILABLE = _can_create_symlinks()

requires_symlinks = pytest.mark.skipif(
    not _SYMLINKS_AVAILABLE,
    reason="symlink creation unavailable (Windows without Developer Mode?)",
)


def make_wm(tmp_path: Path) -> WorkspaceManager:
    return WorkspaceManager(tmp_path / "workspaces")


# ── user directory creation ───────────────────────────────────────────────────


def test_user_dirs_created(tmp_path: Path) -> None:
    wm = make_wm(tmp_path)
    dirs = wm.ensure_user_dirs(TID)

    for key in ("uploads", "cache", "exports"):
        assert key in dirs, f"missing key {key!r}"
        assert dirs[key].is_dir(), f"{key!r} subdir not created"
        dirs[key].relative_to(wm.user_root(TID))  # must be inside user root


def test_user_dirs_idempotent(tmp_path: Path) -> None:
    wm = make_wm(tmp_path)
    wm.ensure_user_dirs(TID)
    wm.ensure_user_dirs(TID)  # second call must not raise


# ── invalid telegram_id ───────────────────────────────────────────────────────


@pytest.mark.parametrize("tid", [0, -1, -100])
def test_blocks_invalid_tid(tmp_path: Path, tid: int) -> None:
    wm = make_wm(tmp_path)
    with pytest.raises(InvalidUserIdError):
        wm.safe_join(tid, "file.txt")


def test_blocks_bool_tid(tmp_path: Path) -> None:
    """bool is a subclass of int; must still be rejected."""
    wm = make_wm(tmp_path)
    with pytest.raises(InvalidUserIdError):
        wm.safe_join(True, "file.txt")  # type: ignore[arg-type]


# ── empty relative path ───────────────────────────────────────────────────────


def test_blocks_empty_relative(tmp_path: Path) -> None:
    wm = make_wm(tmp_path)
    wm.ensure_user_dirs(TID)
    with pytest.raises(WorkspaceError):
        wm.safe_join(TID, "")


# ── absolute / rooted path rejection ─────────────────────────────────────────


@pytest.mark.parametrize(
    "bad",
    [
        "/etc/passwd",
        "/root/.ssh/id_rsa",
    ],
)
def test_blocks_unix_rooted_paths(tmp_path: Path, bad: str) -> None:
    wm = make_wm(tmp_path)
    wm.ensure_user_dirs(TID)
    with pytest.raises(PathTraversalError):
        wm.safe_join(TID, bad)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only drive-letter paths")
@pytest.mark.parametrize(
    "bad",
    [
        "C:\\Windows\\system32",
        "C:/Windows/system32",
        "C:relative",
    ],
)
def test_blocks_windows_drive_paths(tmp_path: Path, bad: str) -> None:
    wm = make_wm(tmp_path)
    wm.ensure_user_dirs(TID)
    with pytest.raises(PathTraversalError):
        wm.safe_join(TID, bad)


# ── path traversal ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "bad",
    [
        "../other_user/secret.txt",
        "uploads/../../other_user/secret.txt",
        "uploads/../../../etc/passwd",
        "../../../etc/passwd",
    ],
)
def test_blocks_traversal(tmp_path: Path, bad: str) -> None:
    wm = make_wm(tmp_path)
    wm.ensure_user_dirs(TID)
    with pytest.raises(PathTraversalError):
        wm.safe_join(TID, bad)


# ── normal paths allowed ──────────────────────────────────────────────────────


def test_allows_normal_path(tmp_path: Path) -> None:
    wm = make_wm(tmp_path)
    wm.ensure_user_dirs(TID)
    result = wm.safe_join(TID, "uploads/file.txt")
    result.relative_to(wm.user_root(TID).resolve())


def test_allows_nested_path(tmp_path: Path) -> None:
    wm = make_wm(tmp_path)
    wm.ensure_user_dirs(TID)
    result = wm.safe_join(TID, "uploads/2024/jan/doc.pdf")
    assert result.name == "doc.pdf"
    assert result.parent.name == "jan"


def test_allows_dotname_file(tmp_path: Path) -> None:
    """Hidden files like .gitkeep are fine."""
    wm = make_wm(tmp_path)
    wm.ensure_user_dirs(TID)
    result = wm.safe_join(TID, "cache/.gitkeep")
    result.relative_to(wm.user_root(TID).resolve())


# ── symlink blocking ──────────────────────────────────────────────────────────


@requires_symlinks
def test_blocks_symlink_escape(tmp_path: Path) -> None:
    """Symlink inside user root that points outside workspace → blocked."""
    wm = make_wm(tmp_path)
    wm.ensure_user_dirs(TID)

    outside = tmp_path / "outside"
    outside.mkdir()
    link = wm.user_root(TID) / "uploads" / "escape_link"
    link.symlink_to(outside)

    with pytest.raises(SymlinkEscapeError):
        wm.safe_join(TID, "uploads/escape_link/secret.txt")


@requires_symlinks
def test_blocks_final_symlink(tmp_path: Path) -> None:
    """Symlink as the final resolved path component → blocked."""
    wm = make_wm(tmp_path)
    wm.ensure_user_dirs(TID)

    real_file = tmp_path / "outside_secret.txt"
    real_file.write_text("secret")
    link = wm.user_root(TID) / "uploads" / "evil_link.txt"
    link.symlink_to(real_file)

    with pytest.raises(SymlinkEscapeError):
        wm.safe_join(TID, "uploads/evil_link.txt")


@requires_symlinks
def test_blocks_intra_workspace_symlink(tmp_path: Path) -> None:
    """Symlink pointing within workspace is still blocked (defence in depth)."""
    wm = make_wm(tmp_path)
    wm.ensure_user_dirs(TID)

    real_dir = wm.user_root(TID) / "cache"
    link = wm.user_root(TID) / "uploads" / "link_to_cache"
    link.symlink_to(real_dir)

    with pytest.raises(SymlinkEscapeError):
        wm.safe_join(TID, "uploads/link_to_cache/file.txt")


# ── create_parent ─────────────────────────────────────────────────────────────


def test_create_parent_creates_intermediate_dirs(tmp_path: Path) -> None:
    wm = make_wm(tmp_path)
    wm.ensure_user_dirs(TID)
    result = wm.safe_join(TID, "uploads/2024/jan/doc.pdf", create_parent=True)
    assert result.parent.is_dir()


def test_create_parent_false_leaves_parents_missing(tmp_path: Path) -> None:
    wm = make_wm(tmp_path)
    wm.ensure_user_dirs(TID)
    result = wm.safe_join(TID, "uploads/nonexistent/doc.pdf", create_parent=False)
    assert not result.parent.exists()
