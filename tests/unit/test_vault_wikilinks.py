"""Wikilink parser unit tests — Phase 10B."""

from __future__ import annotations

import pytest

from kycai.vault.wikilinks import ParsedLink, parse_wikilinks


# ── basic syntax ──────────────────────────────────────────────────────────────


def test_empty_body_returns_empty_list():
    assert parse_wikilinks("") == []


def test_body_without_wikilinks_returns_empty_list():
    assert parse_wikilinks("plain markdown with no brackets at all") == []


def test_single_simple_link():
    links = parse_wikilinks("See [[other-note]] for context.")
    assert len(links) == 1
    assert links[0].target_slug == "other-note"
    assert links[0].display_text is None


def test_link_with_display_text():
    links = parse_wikilinks("Check [[architecture|the architecture doc]].")
    assert len(links) == 1
    assert links[0].target_slug == "architecture"
    assert links[0].display_text == "the architecture doc"


def test_multiple_links_in_same_body_in_source_order():
    body = "[[first]] then some text then [[second|Display]] and [[third]]"
    links = parse_wikilinks(body)
    assert [link.target_slug for link in links] == ["first", "second", "third"]
    assert links[1].display_text == "Display"
    assert links[0].display_text is None
    assert links[2].display_text is None


def test_positions_point_at_opening_bracket():
    body = "prefix [[target]] suffix"
    links = parse_wikilinks(body)
    assert len(links) == 1
    assert links[0].position == body.index("[[")


# ── slug normalisation ────────────────────────────────────────────────────────


def test_uppercase_title_is_lowercased_to_match_slug_convention():
    # [[My Note]] must resolve to the same slug as creating a note
    # titled "My Note" (slugify → "my-note").
    links = parse_wikilinks("[[My Note]]")
    assert len(links) == 1
    assert links[0].target_slug == "my-note"


def test_cyrillic_target_is_transliterated():
    links = parse_wikilinks("[[Заметка]]")
    assert len(links) == 1
    # The exact transliteration comes from slugify; we only assert
    # that it's non-empty and ascii so the link resolves deterministically.
    assert links[0].target_slug
    assert links[0].target_slug.isascii()


def test_surrounding_whitespace_inside_brackets_is_stripped():
    links = parse_wikilinks("[[  padded-slug  ]]")
    assert len(links) == 1
    assert links[0].target_slug == "padded-slug"


# ── edge cases ────────────────────────────────────────────────────────────────


def test_empty_brackets_are_ignored():
    # "[[]]" → slugify raises VaultPathError → skipped silently.
    links = parse_wikilinks("before [[]] after")
    assert links == []


def test_whitespace_only_brackets_are_ignored():
    links = parse_wikilinks("before [[   ]] after")
    assert links == []


def test_display_text_with_only_whitespace_is_normalised_to_none():
    # "[[slug|   ]]" should not emit a blank display string.
    links = parse_wikilinks("[[slug|   ]]")
    assert len(links) == 1
    assert links[0].display_text is None


def test_unbalanced_brackets_do_not_match():
    # Missing closing [] — regex does not match.
    assert parse_wikilinks("[[unclosed") == []
    # Single-bracket form is not a wikilink.
    assert parse_wikilinks("[link](http://example.com)") == []


def test_adjacent_links_without_whitespace():
    links = parse_wikilinks("[[one]][[two]]")
    assert [link.target_slug for link in links] == ["one", "two"]


def test_display_text_can_contain_pipes():
    # Obsidian allows extra pipes inside the display text (some users
    # use them as visual separators). Only the FIRST pipe splits.
    links = parse_wikilinks("[[slug|part A | part B]]")
    assert len(links) == 1
    assert links[0].target_slug == "slug"
    assert links[0].display_text == "part A | part B"


def test_parsed_link_is_frozen_dataclass():
    link = ParsedLink(target_slug="s", display_text=None, position=0)
    with pytest.raises(Exception):
        link.target_slug = "mutated"  # type: ignore[misc]
