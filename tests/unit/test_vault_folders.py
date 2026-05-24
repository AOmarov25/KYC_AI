"""Phase 10A — folder name normalisation + grouping helpers."""
from __future__ import annotations

from dataclasses import dataclass

import pytest

from kycai.vault.folders import (
    INBOX_LABEL,
    FolderError,
    display_folder,
    group_by_folder,
    normalize_folder,
)


# ── normalize_folder ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "raw, expected",
    [
        (None, None),
        ("", None),
        ("   ", None),
        ("work", "work"),
        ("Work", "work"),
        ("PERSONAL", "personal"),
        ("  trim-me  ", "trim-me"),
        ("a", "a"),
        ("a1", "a1"),
        ("project-kycai", "project-kycai"),
        ("with_underscore", "with_underscore"),
        ("a" * 100, "a" * 100),
    ],
)
def test_normalize_folder_accepts_valid_input(raw, expected):
    assert normalize_folder(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "with space",
        "-leading-dash",
        "trailing-dash-",
        "_leading_underscore",
        "trailing_underscore_",
        "with/slash",
        "with.dot",
        "тест",          # cyrillic — keep folders ASCII-only
        "name!",
        "name?",
        "a" * 101,
    ],
)
def test_normalize_folder_rejects_invalid(raw):
    with pytest.raises(FolderError):
        normalize_folder(raw)


# ── display_folder ───────────────────────────────────────────────────────────


def test_display_folder_inbox_for_none():
    assert display_folder(None) == INBOX_LABEL


def test_display_folder_passthrough_for_named():
    assert display_folder("work") == "work"


# ── group_by_folder ──────────────────────────────────────────────────────────


@dataclass
class _NoteStub:
    slug: str
    folder: str | None


def test_group_by_folder_empty():
    assert group_by_folder([]) == {}


def test_group_by_folder_pins_inbox_last():
    notes = [
        _NoteStub("z-task", "work"),
        _NoteStub("inbox-1", None),
        _NoteStub("a-task", "work"),
        _NoteStub("p-1", "personal"),
        _NoteStub("inbox-2", None),
    ]
    grouped = group_by_folder(notes)

    keys = list(grouped.keys())
    # Folders alphabetical, inbox at the bottom regardless of letter.
    assert keys == ["personal", "work", INBOX_LABEL]
    assert [n.slug for n in grouped["work"]] == ["z-task", "a-task"]
    assert [n.slug for n in grouped["personal"]] == ["p-1"]
    assert [n.slug for n in grouped[INBOX_LABEL]] == ["inbox-1", "inbox-2"]


def test_group_by_folder_normalises_inbox_for_missing_attr():
    """Objects without a folder attribute fall to the inbox bucket."""

    class _Bare:
        slug = "no-folder-attr"

    grouped = group_by_folder([_Bare()])
    assert list(grouped.keys()) == [INBOX_LABEL]
    assert grouped[INBOX_LABEL][0].slug == "no-folder-attr"
