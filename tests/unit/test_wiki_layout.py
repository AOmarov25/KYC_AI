"""Karpathy-style three-layer vault layout (Phase 26A)."""

from __future__ import annotations

from kycai.vault.wiki_layout import (
    INBOX,
    WIKI_CONCEPTS,
    WIKI_ENTITIES,
    WIKI_FOLDERS,
    WIKI_SOURCES,
    WIKI_SYNTHESIS,
    is_inbox_folder,
    is_wiki_folder,
    reserved_folders_help,
)


def test_constants_match_documented_folder_names():
    # Operator-facing convention — keep stable.
    assert INBOX == "inbox"
    assert WIKI_SOURCES == "wiki-sources"
    assert WIKI_ENTITIES == "wiki-entities"
    assert WIKI_CONCEPTS == "wiki-concepts"
    assert WIKI_SYNTHESIS == "wiki-synthesis"


def test_wiki_folder_set_covers_all_four_layers():
    assert WIKI_SOURCES in WIKI_FOLDERS
    assert WIKI_ENTITIES in WIKI_FOLDERS
    assert WIKI_CONCEPTS in WIKI_FOLDERS
    assert WIKI_SYNTHESIS in WIKI_FOLDERS
    assert len(WIKI_FOLDERS) == 4


def test_inbox_folder_predicate_accepts_legacy_null():
    # Pre-Phase-26 rows had ``folder IS NULL`` for the default bucket.
    # Keep that interpretation.
    assert is_inbox_folder(None) is True
    assert is_inbox_folder(INBOX) is True


def test_inbox_folder_predicate_rejects_other_names():
    assert is_inbox_folder("personal") is False
    assert is_inbox_folder("wiki-sources") is False
    assert is_inbox_folder("inbox-2") is False


def test_wiki_folder_predicate_only_fires_on_reserved_set():
    for name in WIKI_FOLDERS:
        assert is_wiki_folder(name) is True
    for name in (None, "inbox", "personal", "wiki", "wiki-misc"):
        assert is_wiki_folder(name) is False


def test_reserved_folders_help_lists_all_layers():
    text = reserved_folders_help()
    assert "inbox" in text
    assert "wiki-sources" in text
    assert "wiki-entities" in text
    assert "wiki-concepts" in text
    assert "wiki-synthesis" in text
