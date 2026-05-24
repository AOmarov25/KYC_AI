"""Flat-folder helpers for the Phase 10A vault organisation feature.

Folders are a single string column on ``user_notes``; the rules here
keep folder names safe to embed in URLs, file paths, and partial
indexes:

* Lowercase only.
* Alphanumeric + ``-`` and ``_`` (no slashes — flat, no nesting).
* Length 1..100.
* No leading or trailing dash / underscore.
* Empty string and whitespace-only normalise to ``None`` ("inbox").

The strict pattern is deliberate: callers can pass user-typed input
straight through ``normalize_folder`` without further escaping, and the
DB column doubles as a label set for the folder Prometheus gauges
without cardinality surprises.
"""

from __future__ import annotations

import re
from typing import Iterable

# Two alternatives to the regex deliberately:
#   ^[a-z0-9][a-z0-9\-_]{0,98}[a-z0-9]$  — at least 2 chars, can't start/end with -_
#   ^[a-z0-9]$                            — single-char names
_FOLDER_PATTERN = re.compile(r"^[a-z0-9][a-z0-9\-_]{0,98}[a-z0-9]$|^[a-z0-9]$")

INBOX_LABEL = "inbox"


class FolderError(ValueError):
    """Raised by ``normalize_folder`` for invalid user input."""


def normalize_folder(name: str | None) -> str | None:
    """Normalise a user-supplied folder name.

    * ``None`` and whitespace-only → ``None`` (inbox).
    * Otherwise lowercase + strip; must match _FOLDER_PATTERN.

    Raises :class:`FolderError` for invalid names so callers can surface
    a friendly Telegram error rather than corrupting the DB.
    """
    if name is None:
        return None
    cleaned = name.strip().lower()
    if not cleaned:
        return None
    if not _FOLDER_PATTERN.match(cleaned):
        raise FolderError(
            f"Invalid folder name {name!r}: use lowercase alphanumeric + dash/underscore, "
            f"1-100 chars, no leading/trailing dash."
        )
    return cleaned


def display_folder(folder: str | None) -> str:
    """Human-friendly representation: ``inbox`` for NULL, raw name otherwise."""
    return INBOX_LABEL if folder is None else folder


def group_by_folder(notes: Iterable) -> dict[str, list]:
    """Group an iterable of notes by their folder (NULL → "inbox" key).

    The output dict is sorted by folder name with "inbox" pinned last so
    the Telegram /note list view shows folders alphabetically and
    relegates ungrouped notes to the bottom.
    """
    buckets: dict[str, list] = {}
    for note in notes:
        key = display_folder(getattr(note, "folder", None))
        buckets.setdefault(key, []).append(note)

    def _sort_key(item: tuple[str, list]) -> tuple[int, str]:
        # Pin INBOX_LABEL last; everything else alphabetical.
        name = item[0]
        return (1 if name == INBOX_LABEL else 0, name)

    return dict(sorted(buckets.items(), key=_sort_key))
