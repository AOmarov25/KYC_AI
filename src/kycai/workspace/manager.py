"""Workspace manager — per-user directory isolation and path safety.

Security model
--------------
Each user has an isolated directory tree under WORKSPACE_ROOT/{telegram_id}/.
All path operations must stay inside that tree.

safe_join() enforces:
1. telegram_id is a positive integer (not bool).
2. relative path is non-empty.
3. relative path is not absolute (Unix root or Windows drive).
4. After resolve(), candidate stays inside user_root (catches "..").
5. No symlink at any path component inside the workspace — blocks both
   escape-to-outside symlinks and intra-workspace symlinks.
6. Parent directories are created only after all safety checks pass.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

# ── exceptions ────────────────────────────────────────────────────────────────


class WorkspaceError(Exception):
    """Base class for all workspace errors."""


class PathTraversalError(WorkspaceError):
    """Raised when a path escapes the user's workspace."""


class SymlinkEscapeError(WorkspaceError):
    """Raised when a symlink is detected inside the user workspace."""


class InvalidUserIdError(WorkspaceError):
    """Raised when telegram_id is not a valid positive integer."""


# ── constants ─────────────────────────────────────────────────────────────────

_SUBDIRS: Final = ("uploads", "cache", "exports")


# ── manager ───────────────────────────────────────────────────────────────────


class WorkspaceManager:
    """Manages isolated per-user workspace directories."""

    def __init__(self, root: Path) -> None:
        self._root = Path(root)

    # ── public API ────────────────────────────────────────────────────────────

    def user_root(self, telegram_id: int) -> Path:
        """Return the root directory for *telegram_id* (does not create it)."""
        return self._root / str(telegram_id)

    def ensure_user_dirs(self, telegram_id: int) -> dict[str, Path]:
        """Create and return standard subdirectories for *telegram_id*.

        Returns a dict with keys "uploads", "cache", "exports".
        Safe to call multiple times (exist_ok=True).
        """
        base = self.user_root(telegram_id)
        paths: dict[str, Path] = {}
        for name in _SUBDIRS:
            p = base / name
            p.mkdir(parents=True, exist_ok=True)
            paths[name] = p
        return paths

    def safe_join(
        self,
        telegram_id: int,
        relative: str,
        *,
        create_parent: bool = False,
    ) -> Path:
        """Return a safe absolute path inside *telegram_id*'s workspace.

        Parameters
        ----------
        telegram_id:
            Must be a positive integer (not bool).
        relative:
            A non-empty, non-absolute relative path string.
        create_parent:
            When True, create candidate.parent (and any missing ancestors)
            *after* all safety checks pass.

        Raises
        ------
        InvalidUserIdError
            telegram_id is not a positive int.
        WorkspaceError
            relative is empty.
        PathTraversalError
            Path is absolute, contains a drive letter, or resolves outside
            the user's workspace.
        SymlinkEscapeError
            A symlink is detected at any component within the workspace.
        """
        # ── 1. Validate telegram_id ───────────────────────────────────────────
        # bool is a subclass of int — reject it explicitly.
        if isinstance(telegram_id, bool) or not isinstance(telegram_id, int) or telegram_id <= 0:
            raise InvalidUserIdError(f"telegram_id must be a positive integer, got {telegram_id!r}")

        # ── 2. Validate relative path ─────────────────────────────────────────
        if not relative:
            raise WorkspaceError("relative path must be non-empty")

        rel = Path(relative)

        # ── 3. Reject absolute paths (Unix root or fully-absolute) ────────────
        if rel.is_absolute():
            raise PathTraversalError(f"absolute paths are not allowed: {relative!r}")

        # ── 4. Reject Windows drive letters (enforced on all platforms) ───────
        if rel.drive:
            raise PathTraversalError(f"paths with a drive letter are not allowed: {relative!r}")

        # ── 5. FIRST: Check for symlinks in the unresolved path ───────────────
        user_root = self.user_root(telegram_id)
        self._check_no_symlinks(user_root, rel)

        # ── 6. THEN: Resolve and check containment ────────────────────────────
        resolved_root = user_root.resolve()
        candidate = (user_root / relative).resolve()

        try:
            candidate.relative_to(resolved_root)
        except ValueError:
            raise PathTraversalError(
                f"path {relative!r} resolves outside the user workspace"
            ) from None

        # ── 7. Optionally create parent directories ───────────────────────────
        if create_parent:
            candidate.parent.mkdir(parents=True, exist_ok=True)

        return candidate

    # ── internals ─────────────────────────────────────────────────────────────

    def _check_no_symlinks(self, base: Path, rel: Path) -> None:
        """Walk *base/rel* component by component.

        Raises SymlinkEscapeError as soon as a symlink is encountered.
        Stops early when a component does not yet exist (cannot be a symlink).
        """
        current = base
        for part in rel.parts:
            current = current / part
            # is_symlink() returns True for the link itself, not its target.
            if current.is_symlink():
                raise SymlinkEscapeError(f"symlink detected inside workspace: {current!s}")
            if not current.exists():
                # Non-existent path — further components cannot be symlinks.
                break
