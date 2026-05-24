"""Vault path helpers — slug generation and safe file path resolution.

This module is a thin wrapper around WorkspaceManager.safe_join(): all
containment / symlink / traversal checks are delegated to the workspace
layer so vault helpers cannot open a wider hole than WorkspaceManager
already permits.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from kycai.workspace.manager import WorkspaceManager

# ── slug contract ─────────────────────────────────────────────────────────────
# Slugs are lowercase, ascii-alphanumeric plus `-`. Non-matching runs collapse
# to a single `-`. This matches the Phase 8A ТЗ §4.1 filename pattern.
SLUG_PATTERN = re.compile(r"[^a-z0-9\-]+")
MAX_SLUG_LEN = 100

# Characters that must never appear in a slug even if a caller bypassed
# slugify() — an extra belt-and-braces layer before safe_join().
_FORBIDDEN_SLUG_CHARS = ("/", "\\", "\x00", "\n", "\r")

# Prefix used when the title cannot yield any ASCII character (CJK, emoji,
# symbols-only) — the repository layer handles collision via a UUID suffix
# if two notes happen to land on the same second.
_TIMESTAMP_FALLBACK_PREFIX = "note"


class VaultPathError(Exception):
    """Raised when vault path operations violate safety invariants."""


def _try_transliterate(title: str) -> str:
    """Return *title* with Cyrillic runs transliterated to Latin.

    Uses the ``transliterate`` library's Russian profile. Non-Russian Cyrillic
    (Ukrainian ``і``, Kazakh ``қ``, …) is passed through unchanged and then
    stripped by the ASCII filter — MVP targets Russian-language users.
    If the library is unavailable we fall through to the ASCII filter alone.
    """
    try:
        from transliterate import translit
    except ImportError:
        return title
    try:
        return translit(title, "ru", reversed=True)
    except Exception:
        return title


def _ascii_normalize(s: str) -> str:
    s = s.lower().strip()
    s = SLUG_PATTERN.sub("-", s)
    s = re.sub(r"-+", "-", s)
    return s.strip("-")


def _timestamp_slug(now: Callable[[], datetime] | None) -> str:
    ts_source = now() if now is not None else datetime.now(timezone.utc)
    return f"{_TIMESTAMP_FALLBACK_PREFIX}-{ts_source.strftime('%Y%m%d-%H%M%S')}"


def slugify(title: str, *, _now: Callable[[], datetime] | None = None) -> str:
    """Convert *title* to a safe filename stem.

    Rules
    -----
    * lowercase, ascii-alphanumeric + ``-``
    * Cyrillic Russian is transliterated to Latin first
    * repeated ``-`` collapse; leading/trailing ``-`` are stripped
    * length capped at :data:`MAX_SLUG_LEN` (100)
    * titles that cannot yield any ASCII character (CJK, emoji, symbols-only)
      get a UTC timestamp slug ``note-YYYYMMDD-HHMMSS`` so creation never
      fails on a non-empty title

    Only empty / whitespace-only input raises :class:`VaultPathError`.
    """
    if not title or not title.strip():
        raise VaultPathError("Title cannot be empty")

    candidate = _try_transliterate(title)
    s = _ascii_normalize(candidate)

    if len(s) > MAX_SLUG_LEN:
        s = s[:MAX_SLUG_LEN].rstrip("-")

    if not s:
        s = _timestamp_slug(_now)

    return s


def vault_path_for_user(workspace_root: Path, telegram_id: int) -> Path:
    """Resolve the vault directory for *telegram_id* and ensure it exists.

    Returns `{workspace_root}/{telegram_id}/vault/` after running it through
    WorkspaceManager.safe_join() so traversal / symlink escapes are caught.
    """
    if isinstance(telegram_id, bool) or not isinstance(telegram_id, int) or telegram_id <= 0:
        raise VaultPathError(f"Invalid telegram_id: {telegram_id!r}")

    wm = WorkspaceManager(Path(workspace_root))
    try:
        vault = wm.safe_join(telegram_id, "vault", create_parent=True)
    except Exception as e:  # WorkspaceError + subclasses
        raise VaultPathError(str(e)) from e

    vault.mkdir(parents=True, exist_ok=True)
    return vault


def safe_note_path(vault_dir: Path, slug: str) -> Path:
    """Return the safe path for a note file inside *vault_dir*.

    Safety invariants (all enforced before the return):
    * slug non-empty, no forbidden chars, no parent-traversal sequence
    * slug length within MAX_SLUG_LEN
    * resolved path stays inside vault_dir (guards against e.g. symlink
      swap-outs that `..` alone would not)
    """
    if not slug:
        raise VaultPathError("Slug cannot be empty")

    if ".." in slug:
        raise VaultPathError(f"Slug contains forbidden sequence '..': {slug!r}")
    if any(c in slug for c in _FORBIDDEN_SLUG_CHARS):
        raise VaultPathError(f"Slug contains forbidden character: {slug!r}")
    if len(slug) > MAX_SLUG_LEN:
        raise VaultPathError(f"Slug too long: {len(slug)} > {MAX_SLUG_LEN}")

    filename = f"{slug}.md"
    vault_resolved = vault_dir.resolve()
    full_path = (vault_dir / filename).resolve()

    try:
        full_path.relative_to(vault_resolved)
    except ValueError as e:
        raise VaultPathError(
            f"Resolved path {full_path} escapes vault {vault_resolved}"
        ) from e

    return full_path
