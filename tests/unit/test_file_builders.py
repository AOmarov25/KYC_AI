"""Unit tests for the on-demand file builders.

Each format gets a smoke test that verifies the magic bytes / shape of
the produced file and that round-tripping through the matching reader
still finds the original text. Plus the dispatch + size-cap branches.
"""

from __future__ import annotations

import io
import json
import re
import zipfile

import pytest

from kycai.tools.file_builders import (
    SUPPORTED_FORMATS,
    FileBuildError,
    build_csv,
    build_docx,
    build_epub,
    build_file,
    build_html,
    build_json,
    build_md,
    build_odt,
    build_pptx,
    build_rtf,
    build_txt,
    build_xlsx,
    build_xml,
)


_MD = """# Hello

A paragraph with **bold** and *italic*.

## Sub

- one
- two
- three

```python
def f(x):
    return x + 1
```

| col1 | col2 |
|------|------|
| a    | b    |
"""


# ── plain-text family ───────────────────────────────────────────────────────


def test_txt_plain_passthrough() -> None:
    assert build_txt("hello") == b"hello"


def test_md_plain_passthrough() -> None:
    assert build_md("# hi") == b"# hi"


def test_html_wraps_when_no_doctype() -> None:
    out = build_html("<p>hi</p>", title="t").decode()
    assert "<!doctype html>" in out
    assert "<title>t</title>" in out
    assert "<p>hi</p>" in out


def test_html_passthrough_when_doctype_present() -> None:
    raw = "<!doctype html><html><body>x</body></html>"
    assert build_html(raw).decode() == raw


def test_xml_prepends_declaration_if_missing() -> None:
    out = build_xml("<root><a/></root>").decode()
    assert out.startswith("<?xml")


def test_json_validates_string_input() -> None:
    out = build_json('{"a":1}')
    assert json.loads(out) == {"a": 1}


def test_json_rejects_invalid_string() -> None:
    with pytest.raises(FileBuildError):
        build_json("{not json")


def test_json_serialises_object_input() -> None:
    out = build_json({"a": [1, 2]})
    assert json.loads(out) == {"a": [1, 2]}


def test_csv_writes_rows() -> None:
    out = build_csv([["h1", "h2"], [1, 2], ["x", "y"]]).decode()
    assert out.splitlines() == ["h1,h2", "1,2", "x,y"]


def test_rtf_starts_with_rtf_magic() -> None:
    out = build_rtf("Привет, мир")
    assert out.startswith(b"{\\rtf1")
    # Cyrillic gets escaped as \uNNNN? — verify the marker is present.
    assert b"\\u" in out


# ── office formats — magic bytes + smoke roundtrip ──────────────────────────


def _is_zip(data: bytes) -> bool:
    """Office Open XML / EPUB / ODT all use the ZIP container."""
    return data[:4] == b"PK\x03\x04"


def test_docx_is_zip_with_document_xml() -> None:
    out = build_docx(_MD, title="Report")
    assert _is_zip(out)
    with zipfile.ZipFile(io.BytesIO(out)) as zf:
        names = zf.namelist()
        assert "word/document.xml" in names
        body = zf.read("word/document.xml").decode("utf-8", errors="replace")
        assert "Hello" in body
        assert "Sub" in body
        # Code block content should be present somewhere.
        assert "def f(x)" in body


def test_xlsx_round_trip_via_openpyxl() -> None:
    from openpyxl import load_workbook

    out = build_xlsx([["name", "age"], ["Alice", 30], ["Bob", 25]])
    assert _is_zip(out)
    wb = load_workbook(io.BytesIO(out), read_only=True)
    ws = wb.active
    assert ws is not None
    rows = [tuple(c.value for c in row) for row in ws.iter_rows()]
    assert rows[0] == ("name", "age")
    assert ("Alice", 30) in rows


def test_xlsx_multi_sheet() -> None:
    from openpyxl import load_workbook

    out = build_xlsx(
        {
            "sheets": [
                {"name": "Users", "rows": [["a"], ["b"]]},
                {"name": "Stats", "rows": [["x"], ["y"]]},
            ]
        }
    )
    wb = load_workbook(io.BytesIO(out), read_only=True)
    assert "Users" in wb.sheetnames
    assert "Stats" in wb.sheetnames


def test_pptx_is_zip_with_slides() -> None:
    out = build_pptx(_MD, title="Deck")
    assert _is_zip(out)
    with zipfile.ZipFile(io.BytesIO(out)) as zf:
        slides = [n for n in zf.namelist() if re.match(r"ppt/slides/slide\d+\.xml", n)]
        assert slides, "expected at least one slide xml"


def test_pptx_explicit_slides_list() -> None:
    out = build_pptx(
        [{"title": "S1", "body": ["a", "b"]}, {"title": "S2", "body": ["c"]}],
    )
    with zipfile.ZipFile(io.BytesIO(out)) as zf:
        slide1 = zf.read("ppt/slides/slide1.xml").decode("utf-8", errors="replace")
        assert "S1" in slide1


def test_epub_is_zip_with_oebps() -> None:
    out = build_epub(_MD, title="Book", author="Author")
    assert _is_zip(out)
    with zipfile.ZipFile(io.BytesIO(out)) as zf:
        names = zf.namelist()
        assert any(n.endswith(".opf") for n in names)
        assert any("chap_001.xhtml" in n for n in names)


def test_epub_chapter_list() -> None:
    out = build_epub(
        [
            {"title": "Ch1", "content": "# Body 1"},
            {"title": "Ch2", "content": "# Body 2"},
        ],
        title="Book",
    )
    with zipfile.ZipFile(io.BytesIO(out)) as zf:
        names = zf.namelist()
        assert any("chap_001" in n for n in names)
        assert any("chap_002" in n for n in names)


def test_odt_is_zip_with_content_xml() -> None:
    out = build_odt(_MD, title="Doc")
    assert _is_zip(out)
    with zipfile.ZipFile(io.BytesIO(out)) as zf:
        names = zf.namelist()
        assert "content.xml" in names
        body = zf.read("content.xml").decode("utf-8", errors="replace")
        assert "Hello" in body


# ── dispatch ────────────────────────────────────────────────────────────────


def test_build_file_unknown_format_raises() -> None:
    with pytest.raises(FileBuildError) as ei:
        build_file("xyz", content="x")
    assert "unsupported" in str(ei.value)


def test_build_file_dispatches_to_correct_builder() -> None:
    out = build_file("txt", content="hi")
    assert out == b"hi"
    out_md = build_file("md", content="# hi")
    assert out_md == b"# hi"


def test_build_file_normalizes_format_case_and_dot() -> None:
    assert build_file(".TXT", content="x") == b"x"


def test_build_file_passes_title_to_office_builders() -> None:
    out = build_file("docx", content="body", title="My Title")
    with zipfile.ZipFile(io.BytesIO(out)) as zf:
        body = zf.read("word/document.xml").decode("utf-8", errors="replace")
        assert "My Title" in body


def test_supported_formats_constant_is_complete() -> None:
    # Every format in SUPPORTED_FORMATS must dispatch without raising
    # ``unsupported`` for a trivial smoke input.
    for fmt in SUPPORTED_FORMATS:
        if fmt == "pdf":
            # fpdf2 is optional in some environments — covered by a
            # dedicated test that skips gracefully.
            continue
        try:
            if fmt in ("xlsx", "csv"):
                build_file(fmt, rows=[["a"], ["b"]])
            elif fmt == "json":
                build_file(fmt, content={"a": 1})
            else:
                build_file(fmt, content="x")
        except FileBuildError as exc:  # pragma: no cover
            pytest.fail(f"format {fmt} raised {exc}")


def test_pdf_builds_when_fpdf_available() -> None:
    fpdf = pytest.importorskip("fpdf")  # noqa: F841
    out = build_file("pdf", content="# hi\n\nbody.", title="T")
    assert out.startswith(b"%PDF-")


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
