"""Unit tests for the Phase 24 presentation helpers — smart_split
+ pipe_tables_to_pre — plus their integration into
``markdown_to_telegram_html``.

The goal is to ensure: (a) long messages get split at natural
boundaries instead of chopped mid-word; (b) Markdown pipe tables
turn into aligned ``<pre>`` blocks Telegram can render.
"""

from __future__ import annotations

import re

import pytest

from kycai.telegram.text_format import (
    pipe_tables_to_pre,
    smart_split,
)


# ── smart_split ────────────────────────────────────────────────────────────


def test_smart_split_single_chunk_short_input() -> None:
    assert smart_split("short", 100) == ["short"]


def test_smart_split_breaks_on_paragraph() -> None:
    text = "para one." * 30 + "\n\n" + "para two." * 30
    parts = smart_split(text, len("para one." * 30) + 5)
    assert len(parts) == 2
    assert parts[0].startswith("para one.")
    # First chunk should NOT contain the second paragraph.
    assert "para two." not in parts[0]


def test_smart_split_breaks_on_heading() -> None:
    text = (
        "intro line. " * 20
        + "\n## Next section\n"
        + "more content. " * 20
    )
    parts = smart_split(text, len("intro line. " * 20) + 8)
    # Either of the first chunks is fine — the key is no chunk
    # contains a half-cut "## Ne" mid-word.
    for p in parts:
        assert not re.search(r"##\s*[A-Z][a-z]+\s*$", p), (
            f"chunk ended mid-heading: {p[-30:]!r}"
        )


def test_smart_split_breaks_on_bullet() -> None:
    """A bulleted list should be split at the boundary BETWEEN
    bullets, not in the middle of a bullet's content."""
    text = "Some intro.\n" + "\n- alpha bravo charlie delta " * 20
    parts = smart_split(text, 200)
    # No chunk should end with a partial bullet — i.e. the last
    # bullet word ('delta') should always be the chunk's tail when
    # a chunk ends inside the bullet list.
    rejoined = "\n\n".join(p.strip() for p in parts)
    # Round-trip: every word must survive.
    for word in ("alpha", "bravo", "charlie", "delta"):
        assert word in rejoined, f"word lost on split: {word}"
    # No chunk should end mid-bullet-word (e.g. ending with 'br'
    # of 'bravo'). Concretely: a chunk ending inside a bullet
    # word would NOT contain the rest of that word — so we check
    # that for every chunk, the last partial word (if any) is
    # complete.
    for p in parts:
        # Last whitespace-separated token should be a complete word
        # (i.e. one we'd find in the original).
        last_token = p.rstrip().rsplit(maxsplit=1)
        if not last_token:
            continue
        tail = last_token[-1].rstrip(".,!?")
        if tail.isalpha() and len(tail) >= 2:
            assert tail in text, (
                f"chunk ends mid-word: tail={tail!r}\n"
                f"chunk tail: {p[-50:]!r}"
            )


def test_smart_split_falls_back_to_word_boundary() -> None:
    # No newlines, no periods — only spaces.
    text = "word " * 200
    parts = smart_split(text, 100)
    assert all(len(p) <= 100 for p in parts)
    # No chunk should end mid-word.
    for p in parts:
        assert not re.search(r"\S$", p) or p.endswith("word")


def test_smart_split_avoids_html_tag_split() -> None:
    text = "Begin " * 30 + '<a href="https://very-long-url.example.com/path">link text</a>' + " end" * 30
    parts = smart_split(text, len("Begin " * 30) + 10)
    # No chunk should end with an unclosed `<a` tag.
    for p in parts:
        opens = p.count("<a ")
        closes = p.count("</a>")
        # Either both present or neither — never a half-tag dangling.
        assert opens == closes, (
            f"unbalanced <a>/</a> in chunk: opens={opens} closes={closes}\n{p[-200:]!r}"
        )


def test_smart_split_avoids_breaking_inside_pre() -> None:
    """A long ``<pre>...</pre>`` block at the boundary must be
    moved to the next chunk (or kept whole) instead of split."""
    text = (
        "intro paragraph. " * 20
        + "<pre>line1\nline2\nline3\nline4\nline5\n</pre>"
        + "more text. " * 20
    )
    parts = smart_split(text, len("intro paragraph. " * 20) + 30)
    for p in parts:
        opens = p.count("<pre>")
        closes = p.count("</pre>")
        assert opens == closes, (
            f"unbalanced <pre> in chunk: opens={opens} closes={closes}"
        )


def test_smart_split_chunks_total_equal_input_length_modulo_strip() -> None:
    """smart_split shouldn't drop content — concatenated chunks
    should reproduce the input modulo trailing whitespace
    normalisation."""
    text = (
        "Para one with content.\n\n"
        + "Para two with content.\n\n"
        + "Para three with content."
    )
    parts = smart_split(text, 30)
    rejoined = "\n\n".join(p.strip() for p in parts)
    # All words must survive the round-trip.
    for word in text.split():
        assert word in rejoined, f"lost word: {word}"


# ── pipe_tables_to_pre ────────────────────────────────────────────────────


_SAMPLE_TABLE = (
    "Some intro.\n\n"
    "| col1 | col2 | col3 |\n"
    "|------|------|------|\n"
    "| a    | bb   | ccc  |\n"
    "| dd   | ee   | f    |\n\n"
    "Outro paragraph."
)


def test_table_replaced_with_pre_block() -> None:
    out = pipe_tables_to_pre(_SAMPLE_TABLE)
    assert "<pre>" in out
    assert "</pre>" in out
    assert "Some intro" in out
    assert "Outro paragraph" in out


def test_table_columns_aligned_in_pre() -> None:
    out = pipe_tables_to_pre(_SAMPLE_TABLE)
    pre_match = re.search(r"<pre>(.*?)</pre>", out, re.DOTALL)
    assert pre_match
    body = pre_match.group(1)
    # The header row should be present in plain (unboxed) form.
    assert "col1" in body
    assert "col2" in body
    # All rows should have the same column count when split on
    # multiple-spaces.
    rows = [r for r in body.split("\n") if r.strip()]
    # First is header, second is separator, then data rows.
    assert len(rows) == 4
    # Separator row should be all dashes + spaces.
    assert set(rows[1].replace(" ", "")) <= {"-"}


def test_no_pipes_in_input_returns_unchanged() -> None:
    text = "Just prose with no tables here."
    assert pipe_tables_to_pre(text) == text


def test_pipes_without_separator_are_left_alone() -> None:
    """Pipes can appear in prose ('a | b | c'); without a separator
    row we shouldn't try to render them as a table."""
    text = "Choose one of: option a | option b | option c."
    assert pipe_tables_to_pre(text) == text


def test_table_html_special_chars_escaped() -> None:
    """Table cells get html.escape'd before going into <pre>, so
    a cell containing < / > / & doesn't break Telegram's parser."""
    text = (
        "| col1 | col2 |\n"
        "|------|------|\n"
        "| a<b  | c&d  |\n"
    )
    out = pipe_tables_to_pre(text)
    assert "&lt;" in out and "&amp;" in out
    assert "<b" not in out.replace("<pre>", "").replace("</pre>", "")


# ── md_html integration ──────────────────────────────────────────────────


def test_markdown_to_html_renders_table() -> None:
    """End-to-end: a Markdown table in user prose should come out
    of ``markdown_to_telegram_html`` as a ``<pre>`` block, NOT as
    raw escaped pipes."""
    from kycai.telegram.md_html import markdown_to_telegram_html

    out = markdown_to_telegram_html(_SAMPLE_TABLE)
    assert "<pre>" in out
    # Table rows should NOT appear as escaped pipes outside the pre.
    pre_match = re.search(r"<pre>.*?</pre>", out, re.DOTALL)
    assert pre_match
    outside = out.replace(pre_match.group(0), "")
    assert "|" not in outside or "Some intro" not in outside


def test_markdown_table_inside_code_fence_left_raw() -> None:
    """A pipe-table inside a ``` fence is part of code, not prose
    — must NOT be converted to <pre>."""
    from kycai.telegram.md_html import markdown_to_telegram_html

    src = (
        "Outer.\n\n"
        "```\n"
        "| a | b |\n"
        "|---|---|\n"
        "| 1 | 2 |\n"
        "```"
    )
    out = markdown_to_telegram_html(src)
    # The fence should produce one <pre> with the literal pipes
    # untouched (no width-aligning happened).
    assert "| a | b |" in out


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
