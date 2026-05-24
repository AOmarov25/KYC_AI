"""Phase 8C — MarkdownV2 unified diff rendering."""
from __future__ import annotations

from kycai.vault.diff_render import (
    MAX_DIFF_CHARS_PER_PAGE,
    DiffPage,
    escape_mdv2,
    format_diff_header,
    render_unified_diff,
)


def test_escape_mdv2_escapes_every_special_char() -> None:
    for ch in "_*[]()~`>#+-=|{}.!\\":
        escaped = escape_mdv2(ch)
        assert escaped == "\\" + ch, ch
    assert escape_mdv2("hello world") == "hello world"


def test_escape_mdv2_compound() -> None:
    raw = "file.py (v2) — line count: 42"
    out = escape_mdv2(raw)
    assert out == r"file\.py \(v2\) — line count: 42"


def test_empty_diff_returns_empty_list() -> None:
    assert render_unified_diff("same", "same") == []
    assert render_unified_diff("", "") == []


def test_addition_lines_are_bold() -> None:
    pages = render_unified_diff("", "new line\n")
    assert len(pages) == 1
    content = pages[0].content
    assert "*\\+new line*" in content


def test_deletion_lines_are_italic() -> None:
    pages = render_unified_diff("old line\n", "")
    assert len(pages) == 1
    content = pages[0].content
    assert "_\\-old line_" in content


def test_context_lines_are_escaped_plain() -> None:
    base = "alpha\nbeta\ngamma\n"
    incoming = "alpha\nBETA\ngamma\n"
    pages = render_unified_diff(base, incoming)
    combined = "\n".join(p.content for p in pages)
    # alpha and gamma appear as context; dots would be escaped if present
    assert " alpha" in combined
    assert " gamma" in combined
    # beta → BETA: beta is a deletion (italic), BETA an addition (bold)
    assert "_\\-beta_" in combined
    assert "*\\+BETA*" in combined


def test_diff_headers_rendered_as_inline_code() -> None:
    pages = render_unified_diff(
        "x", "y", label_base="orig", label_incoming="new"
    )
    content = pages[0].content
    # file headers show up inside backticks
    assert "`\\-\\-\\- orig`" in content
    assert "`\\+\\+\\+ new`" in content


def test_hunk_header_rendered_as_inline_code() -> None:
    pages = render_unified_diff("a\n", "b\n")
    content = pages[0].content
    assert "@@" in content
    # Confirm the @@ line is wrapped in a backtick-delimited span
    assert "`@@" in content


def test_pagination_splits_large_diff() -> None:
    # Build a diff that definitely exceeds MAX_DIFF_CHARS_PER_PAGE
    lines_base = "\n".join(f"line {i}" for i in range(200)) + "\n"
    lines_incoming = (
        "\n".join(f"LINE {i}" for i in range(200)) + "\n"
    )
    pages = render_unified_diff(lines_base, lines_incoming)
    assert len(pages) > 1
    for p in pages:
        assert len(p.content) <= MAX_DIFF_CHARS_PER_PAGE + 200
        assert p.total_pages == len(pages)
    assert [p.page_num for p in pages] == list(range(1, len(pages) + 1))


def test_russian_text_handled() -> None:
    base = "Привет, мир!\n"
    incoming = "Привет, мир, как дела?\n"
    pages = render_unified_diff(base, incoming)
    combined = "\n".join(p.content for p in pages)
    assert "Привет" in combined
    # punctuation must be escaped (! is a MarkdownV2 special)
    assert "\\!" in combined


def test_format_diff_header_single_page() -> None:
    page = DiffPage(page_num=1, total_pages=1, content="x")
    header = format_diff_header(page, expected_revision=3, actual_revision=5)
    assert "rev\\=3" in header
    assert "rev\\=5" in header
    assert "часть" not in header


def test_format_diff_header_multi_page() -> None:
    page = DiffPage(page_num=2, total_pages=4, content="x")
    header = format_diff_header(page, expected_revision=1, actual_revision=2)
    assert "часть 2/4" in header
