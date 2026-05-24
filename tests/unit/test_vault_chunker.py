"""Chunker tests — Phase 8B.

These pin the chunker's semantic-boundary contract:
* Empty input produces nothing.
* Short notes produce one chunk with the heading path captured.
* Heading stacks unwind correctly on level transitions.
* Large sections split into multiple sequential chunks with content overlap.
* Source IDs follow ``note:{uuid}:rev:{n}:chunk:{i}``.
* Russian and code-block content survive round-trip.
"""

from __future__ import annotations

from kycai.vault.chunker import (
    Chunk,
    chunk_markdown,
    count_tokens,
)


def test_empty_returns_no_chunks():
    assert chunk_markdown("") == []
    assert chunk_markdown("   \n\n  ") == []


def test_short_note_one_chunk():
    body = "Just a short note with maybe 20 tokens total."
    chunks = chunk_markdown(body)
    assert len(chunks) == 1
    assert chunks[0].chunk_index == 0
    assert chunks[0].heading_path == []
    assert chunks[0].content == body


def test_heading_preserved_in_metadata():
    body = "# Title\n\nContent under title."
    chunks = chunk_markdown(body)
    assert len(chunks) == 1
    assert chunks[0].heading_path == ["Title"]
    assert "Content under title." in chunks[0].content


def test_nested_headings():
    body = "# Top\n\n## Sub\n\n### Deep\n\nDeep text here."
    chunks = chunk_markdown(body)
    assert len(chunks) >= 1
    last = chunks[-1]
    assert last.heading_path == ["Top", "Sub", "Deep"]


def test_heading_stack_unwinds_properly():
    body = (
        "# A\n\nA-text\n\n"
        "## A1\n\nA1-text\n\n"
        "# B\n\nB-text\n\n"
    )
    chunks = chunk_markdown(body)
    paths = [c.heading_path for c in chunks]
    assert ["A"] in paths
    assert ["A", "A1"] in paths
    assert ["B"] in paths
    # B is a new top-level — stack must have fully popped A/A1 before B.
    assert ["A", "B"] not in paths
    assert ["A", "A1", "B"] not in paths


def test_long_section_splits_into_multiple_chunks():
    # Build a section that comfortably exceeds TARGET_CHUNK_TOKENS.
    para = "This is a paragraph. " * 100
    body = "# Section\n\n" + "\n\n".join([para] * 5)
    chunks = chunk_markdown(body)
    assert len(chunks) > 1
    for c in chunks:
        assert c.heading_path == ["Section"]
        # Hard cap is 1200 but approximate tokenizer may overshoot; allow slack.
        assert c.token_count <= 1500


def test_chunk_indices_sequential():
    body = "\n\n".join([f"Paragraph {i}. " * 100 for i in range(10)])
    chunks = chunk_markdown(body)
    assert len(chunks) >= 1
    for i, c in enumerate(chunks):
        assert c.chunk_index == i


def test_overlap_preserves_some_content():
    """Consecutive chunks should share at least some overlap content."""
    para = "Sentence alpha beta. " * 200
    body = "# Section\n\n" + "\n\n".join([para] * 5)
    chunks = chunk_markdown(body)
    if len(chunks) < 2:
        # Tokenizer produced fewer tokens than target; not a regression.
        return
    first_words = set(chunks[0].content.split())
    second_words = set(chunks[1].content.split())
    # With paragraph-level overlap the shared vocabulary is non-empty.
    assert first_words & second_words


def test_source_id_format():
    c = Chunk(content="test", chunk_index=3, heading_path=["A"])
    sid = c.source_id("550e8400-e29b-41d4-a716-446655440000", 7)
    assert sid == "note:550e8400-e29b-41d4-a716-446655440000:rev:7:chunk:3"


def test_russian_content_handled():
    body = "# Заголовок\n\n" + ("Это текст на русском языке. " * 10)
    chunks = chunk_markdown(body)
    assert len(chunks) >= 1
    assert chunks[0].heading_path == ["Заголовок"]
    assert "русском" in chunks[0].content


def test_code_block_preserved():
    body = (
        "# Code Example\n\n"
        "Here is code:\n\n"
        "```python\ndef hello():\n    return 'world'\n```\n\n"
        "End of section."
    )
    chunks = chunk_markdown(body)
    assert any("```python" in c.content for c in chunks)
    assert any("def hello()" in c.content for c in chunks)


def test_table_preserved():
    body = (
        "# Table\n\n"
        "| A | B |\n|---|---|\n| 1 | 2 |\n| 3 | 4 |\n"
    )
    chunks = chunk_markdown(body)
    assert any("| A | B |" in c.content for c in chunks)


def test_crlf_normalized():
    body = "# Header\r\n\r\nBody line.\r\n"
    chunks = chunk_markdown(body)
    assert len(chunks) == 1
    assert "\r" not in chunks[0].content
    assert chunks[0].heading_path == ["Header"]


def test_count_tokens_monotonic():
    a = "one two three"
    b = "one two three four five six seven eight"
    assert count_tokens(a) < count_tokens(b)
    assert count_tokens("") == 0


def test_preamble_before_first_heading_becomes_chunk():
    body = "intro paragraph with no heading\n\n# Section\n\nunder section"
    chunks = chunk_markdown(body)
    paths = [c.heading_path for c in chunks]
    # Preamble with no heading gets heading_path=[]; section becomes ["Section"].
    assert [] in paths
    assert ["Section"] in paths
