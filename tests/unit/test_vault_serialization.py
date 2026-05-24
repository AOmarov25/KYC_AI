"""Serialization tests for the Obsidian vault — Phase 8A."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest

from kycai.vault.serialization import (
    MAX_NOTE_SIZE_BYTES_HARD,
    NoteContent,
    strip_unsafe_markdown,
)


def _make_note(**overrides) -> NoteContent:
    base = dict(
        id=uuid.uuid4(),
        title="Sample",
        tags=["alpha", "beta"],
        created_at=datetime(2026, 4, 21, 10, 0, tzinfo=timezone.utc),
        updated_at=datetime(2026, 4, 21, 10, 30, tzinfo=timezone.utc),
        revision=1,
        body="# Heading\n\nParagraph.\n",
    )
    base.update(overrides)
    return NoteContent(**base)


# ── roundtrip ────────────────────────────────────────────────────────────────


def test_roundtrip_preserves_all_fields():
    note = _make_note(revision=3)
    restored = NoteContent.from_markdown(note.to_markdown())
    assert restored.id == note.id
    assert restored.title == note.title
    assert restored.tags == note.tags
    assert restored.created_at == note.created_at
    assert restored.updated_at == note.updated_at
    assert restored.revision == note.revision
    assert restored.body == note.body


def test_roundtrip_russian_content():
    note = _make_note(
        title="Моя заметка",
        tags=["личное"],
        body="# Привет мир\n\nТест **русский** текст.\n",
    )
    restored = NoteContent.from_markdown(note.to_markdown())
    assert restored.title == "Моя заметка"
    assert restored.tags == ["личное"]
    assert "Привет мир" in restored.body


def test_roundtrip_empty_tags():
    note = _make_note(tags=[])
    restored = NoteContent.from_markdown(note.to_markdown())
    assert restored.tags == []


def test_roundtrip_empty_body_survives():
    note = _make_note(body="")
    md = note.to_markdown()
    restored = NoteContent.from_markdown(md)
    assert restored.body == ""


def test_size_bytes_reflects_full_serialization():
    note = _make_note(body="x" * 500)
    size = note.size_bytes()
    assert size >= 500
    assert size == len(note.to_markdown().encode("utf-8"))


# ── malformed input ──────────────────────────────────────────────────────────


def test_missing_delimiters_raises():
    with pytest.raises(ValueError, match="delimiters"):
        NoteContent.from_markdown("no frontmatter here\njust body\n")


def test_missing_id_raises():
    md = (
        "---\n"
        "title: Test\n"
        "tags: []\n"
        "created_at: 2026-04-21T10:00:00+00:00\n"
        "updated_at: 2026-04-21T10:00:00+00:00\n"
        "revision: 1\n"
        "---\n"
        "Body"
    )
    with pytest.raises(ValueError, match="id"):
        NoteContent.from_markdown(md)


def test_missing_title_raises():
    md = (
        f"---\n"
        f"id: {uuid.uuid4()}\n"
        f"tags: []\n"
        f"created_at: 2026-04-21T10:00:00+00:00\n"
        f"updated_at: 2026-04-21T10:00:00+00:00\n"
        f"revision: 1\n"
        f"---\n"
        f"Body"
    )
    with pytest.raises(ValueError, match="title"):
        NoteContent.from_markdown(md)


def test_tags_must_be_list_not_string():
    md = (
        f"---\n"
        f"id: {uuid.uuid4()}\n"
        f"title: Test\n"
        f"tags: not-a-list\n"
        f"created_at: 2026-04-21T10:00:00+00:00\n"
        f"updated_at: 2026-04-21T10:00:00+00:00\n"
        f"revision: 1\n"
        f"---\n"
        f"Body"
    )
    with pytest.raises(ValueError, match="tags"):
        NoteContent.from_markdown(md)


def test_invalid_id_raises():
    md = (
        "---\n"
        "id: not-a-uuid\n"
        "title: Test\n"
        "tags: []\n"
        "created_at: 2026-04-21T10:00:00+00:00\n"
        "updated_at: 2026-04-21T10:00:00+00:00\n"
        "revision: 1\n"
        "---\n"
        "Body"
    )
    with pytest.raises(ValueError, match="id"):
        NoteContent.from_markdown(md)


def test_invalid_timestamp_raises():
    md = (
        f"---\n"
        f"id: {uuid.uuid4()}\n"
        f"title: Test\n"
        f"tags: []\n"
        f"created_at: not-a-date\n"
        f"updated_at: 2026-04-21T10:00:00+00:00\n"
        f"revision: 1\n"
        f"---\n"
        f"Body"
    )
    with pytest.raises(ValueError):
        NoteContent.from_markdown(md)


def test_hard_size_cap():
    huge = "x" * (MAX_NOTE_SIZE_BYTES_HARD + 1)
    with pytest.raises(ValueError, match="size cap"):
        NoteContent.from_markdown(huge)


# ── strip_unsafe_markdown ────────────────────────────────────────────────────


def test_strip_removes_embeds():
    assert strip_unsafe_markdown("Hello ![[attached.png]] world") == "Hello  world"


def test_strip_removes_html_tags_but_keeps_text():
    assert strip_unsafe_markdown("Hello <b>bold</b> world") == "Hello bold world"


def test_strip_removes_script_content_entirely():
    body = "Safe <script>alert('xss')</script> content"
    result = strip_unsafe_markdown(body)
    assert "alert" not in result
    assert result == "Safe  content"


def test_strip_removes_style_content_entirely():
    body = "Before <style>body { color: red; }</style> after"
    result = strip_unsafe_markdown(body)
    assert "color" not in result
    assert result == "Before  after"


def test_strip_preserves_wikilinks_as_text():
    body = "See [[other-note]] for details"
    assert "[[other-note]]" in strip_unsafe_markdown(body)


def test_strip_preserves_hashtags():
    body = "This has #important and #tag2 tags"
    result = strip_unsafe_markdown(body)
    assert "#important" in result
    assert "#tag2" in result


def test_strip_preserves_code_blocks():
    body = "```python\nprint('hello')\n```"
    result = strip_unsafe_markdown(body)
    assert "print" in result
    assert "hello" in result


def test_strip_preserves_headings_and_paragraphs():
    body = "# Heading\n\nParagraph text.\n\n- list item 1\n- list item 2"
    assert strip_unsafe_markdown(body) == body
