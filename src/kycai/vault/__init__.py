"""Obsidian-style vault sub-package (Phase 8A).

Thin layer over the existing WorkspaceManager that adds vault-specific
concerns:
* slugify() — title → filename stem
* vault_path_for_user() — resolve + guard the per-user vault directory
* safe_note_path() — resolve + guard a single note path within the vault

All path-safety invariants (traversal, symlinks, absolute paths) are
delegated to WorkspaceManager.safe_join(), so vault helpers cannot open
a wider hole than what the workspace layer already permits.
"""

from kycai.vault.paths import (
    MAX_SLUG_LEN,
    VaultPathError,
    safe_note_path,
    slugify,
    vault_path_for_user,
)
from kycai.vault import metrics  # noqa: F401 — ensures counter registration
from kycai.vault.repository import (
    NoteNotFound,
    RevisionConflict,
    VaultError,
    VaultFeatureDisabled,
    VaultQuotaExceeded,
    VaultRepository,
)
from kycai.vault.serialization import (
    MAX_NOTE_SIZE_BYTES_HARD,
    NoteContent,
    strip_unsafe_markdown,
)

__all__ = [
    "MAX_NOTE_SIZE_BYTES_HARD",
    "MAX_SLUG_LEN",
    "NoteContent",
    "NoteNotFound",
    "RevisionConflict",
    "VaultError",
    "VaultFeatureDisabled",
    "VaultPathError",
    "VaultQuotaExceeded",
    "VaultRepository",
    "safe_note_path",
    "slugify",
    "strip_unsafe_markdown",
    "vault_path_for_user",
]
