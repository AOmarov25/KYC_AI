"""Builders that turn a structured spec into binary file payloads.

Each ``build_<fmt>`` function returns ``bytes`` ready to be sent as a
Telegram document. The builders do not touch I/O — they take Python
data, serialise to memory, and return the result. Failures raise
:class:`FileBuildError` with a short reason; callers (the LLM tool
executor) translate that into a JSON error result.

Supported formats mirror the bot's *read* capabilities (see
``file_processing.py``) so the model can echo the same family of
inputs it accepts: docx / pptx / xlsx / epub / odt / pdf / html / md /
txt / csv / json / xml / rtf.

Office documents accept Markdown-shaped content for ergonomics — the
LLM doesn't need to learn five different schemas, just emit a
well-structured Markdown string. Spreadsheets take rows; epub takes
chapters; everything else is plain text.
"""

from __future__ import annotations

import csv
import io
import json as _json
import re
from dataclasses import dataclass
from typing import Any
from xml.sax.saxutils import escape as _xml_escape

# These imports are deferred to keep import-time cheap on hot paths
# that don't build files. Each builder imports its lib lazily.


class FileBuildError(Exception):
    """Raised when a builder cannot produce output from the given spec."""


# --- helpers -----------------------------------------------------------------


@dataclass(frozen=True)
class _MdBlock:
    kind: str   # "h1" | "h2" | "h3" | "p" | "code" | "ul" | "ol" | "table" | "hr"
    text: str = ""
    items: tuple[str, ...] = ()
    rows: tuple[tuple[str, ...], ...] = ()
    lang: str = ""


_HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(.*)$")
_FENCE_RE = re.compile(r"^\s{0,3}```([a-zA-Z0-9_+\-]*)\s*$")
_HR_RE = re.compile(r"^\s{0,3}(?:[-*_]\s*){3,}$")
_UL_RE = re.compile(r"^\s{0,3}[-*+]\s+(.*)$")
_OL_RE = re.compile(r"^\s{0,3}\d+[.)]\s+(.*)$")


def _parse_markdown(src: str) -> list[_MdBlock]:
    """A *minimal* Markdown parser tailored to LLM output.

    Recognises the constructs LLMs reliably emit (headings, paragraphs,
    bullet/ordered lists, fenced code, tables, horizontal rules). It is
    intentionally small — anything fancier (links, inline emphasis) is
    handled by the format-specific builder if the underlying library
    supports it, or passed through as plain text.
    """
    blocks: list[_MdBlock] = []
    lines = (src or "").splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]

        if not line.strip():
            i += 1
            continue

        if _HR_RE.match(line):
            blocks.append(_MdBlock(kind="hr"))
            i += 1
            continue

        h = _HEADING_RE.match(line)
        if h:
            level = min(len(h.group(1)), 3)
            blocks.append(_MdBlock(kind=f"h{level}", text=h.group(2).strip()))
            i += 1
            continue

        f = _FENCE_RE.match(line)
        if f:
            lang = f.group(1) or ""
            buf: list[str] = []
            i += 1
            while i < len(lines) and not _FENCE_RE.match(lines[i]):
                buf.append(lines[i])
                i += 1
            i += 1   # skip closing fence (or EOF)
            blocks.append(_MdBlock(kind="code", text="\n".join(buf), lang=lang))
            continue

        # Tables — pipe-delimited with a separator row of dashes.
        if line.lstrip().startswith("|") and i + 1 < len(lines):
            sep = lines[i + 1].strip()
            if re.match(r"^\|?\s*:?-{2,}.*\|", sep):
                rows: list[tuple[str, ...]] = []
                while i < len(lines) and lines[i].lstrip().startswith("|"):
                    cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                    rows.append(tuple(cells))
                    i += 1
                # Drop separator row.
                rows = [rows[0]] + rows[2:] if len(rows) >= 2 else rows
                blocks.append(_MdBlock(kind="table", rows=tuple(rows)))
                continue

        # Lists.
        if _UL_RE.match(line) or _OL_RE.match(line):
            ordered = bool(_OL_RE.match(line))
            items: list[str] = []
            while i < len(lines) and (
                _UL_RE.match(lines[i]) if not ordered else _OL_RE.match(lines[i])
            ):
                m = (_OL_RE if ordered else _UL_RE).match(lines[i])
                items.append(m.group(1).strip())  # type: ignore[union-attr]
                i += 1
            blocks.append(_MdBlock(kind="ol" if ordered else "ul", items=tuple(items)))
            continue

        # Paragraph — accumulate until blank line.
        para: list[str] = [line]
        i += 1
        while i < len(lines) and lines[i].strip() and not (
            _HEADING_RE.match(lines[i])
            or _FENCE_RE.match(lines[i])
            or _UL_RE.match(lines[i])
            or _OL_RE.match(lines[i])
            or _HR_RE.match(lines[i])
        ):
            para.append(lines[i])
            i += 1
        blocks.append(_MdBlock(kind="p", text=" ".join(s.strip() for s in para)))

    return blocks


def _strip_inline_md(text: str) -> str:
    """Drop ``**``, ``*``, ``_``, ```` ` `` so plain-text targets read
    cleanly. Applied only when the underlying writer doesn't render
    inline emphasis on its own."""
    s = re.sub(r"\*\*([^*]+)\*\*", r"\1", text)
    s = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"\1", s)
    s = re.sub(r"`([^`\n]+)`", r"\1", s)
    return s


def _coerce_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, (list, tuple)):
        return "\n\n".join(_coerce_text(p) for p in content)
    if isinstance(content, dict):
        # Deterministic JSON for diffability.
        return _json.dumps(content, ensure_ascii=False, indent=2, sort_keys=True)
    return str(content)


def _coerce_rows(rows: Any) -> list[list[Any]]:
    if not isinstance(rows, list):
        raise FileBuildError("rows must be a list of lists")
    out: list[list[Any]] = []
    for r in rows:
        if isinstance(r, (list, tuple)):
            out.append(list(r))
        elif isinstance(r, dict):
            # Allow the LLM to emit row-of-objects; flatten by key order
            # of the first row (stable since Python 3.7).
            keys = list(out[0]) if out else list(r.keys())
            out.append([r.get(k, "") for k in keys])
        else:
            out.append([r])
    return out


# --- text-ish builders -------------------------------------------------------


def build_txt(content: Any) -> bytes:
    return _coerce_text(content).encode("utf-8")


def build_md(content: Any) -> bytes:
    return _coerce_text(content).encode("utf-8")


def build_html(content: Any, *, title: str | None = None) -> bytes:
    body = _coerce_text(content)
    if "<html" in body.lower() or "<!doctype" in body.lower():
        return body.encode("utf-8")
    head = (
        f"<title>{_xml_escape(title)}</title>"
        if title
        else "<title>document</title>"
    )
    return (
        f"<!doctype html><html><head><meta charset=\"utf-8\">{head}</head>"
        f"<body>{body}</body></html>"
    ).encode("utf-8")


def build_xml(content: Any) -> bytes:
    body = _coerce_text(content).strip()
    if not body.startswith("<?xml"):
        body = '<?xml version="1.0" encoding="UTF-8"?>\n' + body
    return body.encode("utf-8")


def build_json(content: Any) -> bytes:
    if isinstance(content, str):
        # Validate so we don't ship malformed JSON downstream.
        try:
            parsed = _json.loads(content)
        except _json.JSONDecodeError as exc:
            raise FileBuildError(f"json content is not valid JSON: {exc}") from exc
        return _json.dumps(parsed, ensure_ascii=False, indent=2).encode("utf-8")
    return _json.dumps(content, ensure_ascii=False, indent=2).encode("utf-8")


def build_csv(rows: Any) -> bytes:
    data = _coerce_rows(rows)
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    for row in data:
        writer.writerow(["" if c is None else str(c) for c in row])
    return buf.getvalue().encode("utf-8")


def build_rtf(content: Any) -> bytes:
    """RTF 1.5 ASCII-safe — escapes Unicode as \\u<n>?."""
    text = _coerce_text(content)

    def _esc(ch: str) -> str:
        if ch == "\\":
            return "\\\\"
        if ch in "{}":
            return "\\" + ch
        if ch == "\n":
            return "\\par\n"
        cp = ord(ch)
        if cp < 128:
            return ch
        # RTF \u takes a signed 16-bit; Unicode beyond BMP needs surrogates.
        if cp > 0xFFFF:
            cp1 = 0xD800 + ((cp - 0x10000) >> 10)
            cp2 = 0xDC00 + ((cp - 0x10000) & 0x3FF)
            return f"\\u{cp1 - 0x10000 if cp1 > 0x7FFF else cp1}?\\u{cp2 - 0x10000 if cp2 > 0x7FFF else cp2}?"
        signed = cp - 0x10000 if cp > 0x7FFF else cp
        return f"\\u{signed}?"

    body = "".join(_esc(c) for c in text)
    return (
        "{\\rtf1\\ansi\\deff0{\\fonttbl{\\f0 Helvetica;}}\\fs24 "
        f"{body}}}"
    ).encode("ascii", errors="replace")


# --- office builders ---------------------------------------------------------


def build_docx(content: Any, *, title: str | None = None) -> bytes:
    """python-docx-backed Markdown → .docx."""
    try:
        from docx import Document
    except Exception as exc:  # pragma: no cover - import guard
        raise FileBuildError(f"python-docx not available: {exc}") from exc

    doc = Document()
    if title:
        doc.core_properties.title = title
        doc.add_heading(title, level=0)

    for blk in _parse_markdown(_coerce_text(content)):
        if blk.kind in ("h1", "h2", "h3"):
            doc.add_heading(blk.text, level=int(blk.kind[1]))
        elif blk.kind == "p":
            doc.add_paragraph(_strip_inline_md(blk.text))
        elif blk.kind == "code":
            p = doc.add_paragraph()
            run = p.add_run(blk.text)
            run.font.name = "Courier New"
        elif blk.kind == "ul":
            for it in blk.items:
                doc.add_paragraph(_strip_inline_md(it), style="List Bullet")
        elif blk.kind == "ol":
            for it in blk.items:
                doc.add_paragraph(_strip_inline_md(it), style="List Number")
        elif blk.kind == "table" and blk.rows:
            cols = max(len(r) for r in blk.rows)
            tbl = doc.add_table(rows=len(blk.rows), cols=cols)
            for r_idx, row in enumerate(blk.rows):
                for c_idx in range(cols):
                    tbl.rows[r_idx].cells[c_idx].text = (
                        row[c_idx] if c_idx < len(row) else ""
                    )
        elif blk.kind == "hr":
            doc.add_paragraph("─" * 40)

    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def build_xlsx(rows: Any, *, sheet_name: str = "Sheet1") -> bytes:
    """openpyxl-backed builder.

    Accepts either:
      * ``[[...], [...]]`` — single sheet, the rows.
      * ``{"sheets": [{"name": ..., "rows": [[...]]}, ...]}``
    """
    try:
        from openpyxl import Workbook
    except Exception as exc:  # pragma: no cover
        raise FileBuildError(f"openpyxl not available: {exc}") from exc

    wb = Workbook()
    wb.remove(wb.active)

    if isinstance(rows, dict) and "sheets" in rows:
        sheets = rows["sheets"]
        if not isinstance(sheets, list) or not sheets:
            raise FileBuildError("xlsx 'sheets' must be a non-empty list")
        for s in sheets:
            name = (s.get("name") or "Sheet")[:31] if isinstance(s, dict) else "Sheet"
            ws = wb.create_sheet(title=name)
            for row in _coerce_rows((s or {}).get("rows", [])):
                ws.append(row)
    else:
        ws = wb.create_sheet(title=sheet_name[:31])
        for row in _coerce_rows(rows):
            ws.append(row)

    if not wb.sheetnames:
        wb.create_sheet(title=sheet_name[:31])

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def build_pptx(content: Any, *, title: str | None = None) -> bytes:
    """python-pptx — slides separated by ``---`` in Markdown content,
    or an explicit list of ``{"title", "body"}`` slide dicts."""
    try:
        from pptx import Presentation
        from pptx.util import Inches, Pt
    except Exception as exc:  # pragma: no cover
        raise FileBuildError(f"python-pptx not available: {exc}") from exc

    prs = Presentation()
    blank = prs.slide_layouts[5]   # title-only

    def _add_slide(slide_title: str, body_lines: list[str]) -> None:
        slide = prs.slides.add_slide(blank)
        slide.shapes.title.text = slide_title or ""
        if body_lines:
            tx = slide.shapes.add_textbox(
                Inches(0.5), Inches(1.5), Inches(9), Inches(5.5)
            ).text_frame
            tx.word_wrap = True
            for idx, line in enumerate(body_lines):
                p = tx.paragraphs[0] if idx == 0 else tx.add_paragraph()
                p.text = _strip_inline_md(line)
                p.font.size = Pt(18)

    if isinstance(content, list) and content and isinstance(content[0], dict):
        if title:
            _add_slide(title, [])
        for s in content:
            body = s.get("body") or s.get("bullets") or []
            if isinstance(body, str):
                body = [body]
            _add_slide(str(s.get("title", "")), [str(b) for b in body])
    else:
        text = _coerce_text(content)
        slides_src = re.split(r"^\s*-{3,}\s*$", text, flags=re.MULTILINE)
        if title:
            _add_slide(title, [])
        for src in slides_src:
            blocks = _parse_markdown(src)
            slide_title = ""
            body: list[str] = []
            for b in blocks:
                if b.kind in ("h1", "h2", "h3") and not slide_title:
                    slide_title = b.text
                elif b.kind == "p":
                    body.append(b.text)
                elif b.kind in ("ul", "ol"):
                    body.extend(b.items)
                elif b.kind == "code":
                    body.extend(b.text.splitlines())
            if slide_title or body:
                _add_slide(slide_title, body)

    if not prs.slides:
        _add_slide(title or "Empty", [])

    out = io.BytesIO()
    prs.save(out)
    return out.getvalue()


def build_epub(
    content: Any,
    *,
    title: str | None = None,
    author: str | None = None,
) -> bytes:
    """ebooklib EPUB3.

    Accepts either:
      * Markdown string — treated as a single chapter.
      * ``[{"title": ..., "content": "<markdown>"}, ...]`` — explicit
        chapter list.
    """
    try:
        from ebooklib import epub
    except Exception as exc:  # pragma: no cover
        raise FileBuildError(f"ebooklib not available: {exc}") from exc

    book = epub.EpubBook()
    book.set_identifier(f"kycai-{abs(hash((title, author, str(content)[:200])))}")
    book.set_title(title or "Document")
    book.set_language("ru")
    if author:
        book.add_author(author)

    chapters_input: list[dict[str, str]]
    if isinstance(content, list) and content and isinstance(content[0], dict):
        chapters_input = [
            {
                "title": str(c.get("title", f"Chapter {i + 1}")),
                "content": _coerce_text(c.get("content", "")),
            }
            for i, c in enumerate(content)
        ]
    else:
        chapters_input = [
            {"title": title or "Chapter 1", "content": _coerce_text(content)}
        ]

    epub_chapters = []
    for i, ch in enumerate(chapters_input, start=1):
        html_body_parts: list[str] = []
        for blk in _parse_markdown(ch["content"]):
            if blk.kind in ("h1", "h2", "h3"):
                html_body_parts.append(
                    f"<{blk.kind}>{_xml_escape(blk.text)}</{blk.kind}>"
                )
            elif blk.kind == "p":
                html_body_parts.append(f"<p>{_xml_escape(blk.text)}</p>")
            elif blk.kind == "code":
                html_body_parts.append(
                    f"<pre><code>{_xml_escape(blk.text)}</code></pre>"
                )
            elif blk.kind == "ul":
                items = "".join(f"<li>{_xml_escape(x)}</li>" for x in blk.items)
                html_body_parts.append(f"<ul>{items}</ul>")
            elif blk.kind == "ol":
                items = "".join(f"<li>{_xml_escape(x)}</li>" for x in blk.items)
                html_body_parts.append(f"<ol>{items}</ol>")
            elif blk.kind == "hr":
                html_body_parts.append("<hr/>")
        chap = epub.EpubHtml(
            title=ch["title"],
            file_name=f"chap_{i:03d}.xhtml",
            lang="ru",
        )
        chap.set_content(
            f"<html><head><title>{_xml_escape(ch['title'])}</title></head>"
            f"<body><h1>{_xml_escape(ch['title'])}</h1>"
            f"{''.join(html_body_parts)}</body></html>"
        )
        book.add_item(chap)
        epub_chapters.append(chap)

    book.toc = tuple(epub_chapters)
    book.spine = ["nav", *epub_chapters]
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())

    out = io.BytesIO()
    epub.write_epub(out, book)
    return out.getvalue()


def build_odt(content: Any, *, title: str | None = None) -> bytes:
    """odfpy-backed ODT (LibreOffice Writer)."""
    try:
        from odf.opendocument import OpenDocumentText
        from odf.style import ParagraphProperties, Style, TextProperties
        from odf.text import H, List, ListItem, P
    except Exception as exc:  # pragma: no cover
        raise FileBuildError(f"odfpy not available: {exc}") from exc

    doc = OpenDocumentText()

    code_style = Style(name="Code", family="paragraph")
    code_style.addElement(TextProperties(fontname="Courier New", fontsize="11pt"))
    code_style.addElement(ParagraphProperties(margintop="0.1cm", marginbottom="0.1cm"))
    doc.styles.addElement(code_style)

    if title:
        doc.text.addElement(H(outlinelevel=1, text=title))

    for blk in _parse_markdown(_coerce_text(content)):
        if blk.kind in ("h1", "h2", "h3"):
            doc.text.addElement(H(outlinelevel=int(blk.kind[1]), text=blk.text))
        elif blk.kind == "p":
            doc.text.addElement(P(text=_strip_inline_md(blk.text)))
        elif blk.kind == "code":
            for line in blk.text.splitlines() or [""]:
                doc.text.addElement(P(stylename="Code", text=line))
        elif blk.kind in ("ul", "ol"):
            lst = List()
            for it in blk.items:
                li = ListItem()
                li.addElement(P(text=_strip_inline_md(it)))
                lst.addElement(li)
            doc.text.addElement(lst)
        elif blk.kind == "hr":
            doc.text.addElement(P(text="─" * 40))

    out = io.BytesIO()
    doc.write(out)
    return out.getvalue()


def build_pdf(content: Any, *, title: str | None = None) -> bytes:
    """fpdf2-backed PDF.

    fpdf2 ships a Unicode-capable core with built-in fonts, but the
    base 14 PDF fonts only cover Latin-1. For Cyrillic / Greek content
    we register a TrueType font shipped with the container — DejaVu
    Sans, present in ``fonts-dejavu-core`` (already installed for other
    text utilities).
    """
    try:
        from fpdf import FPDF
        from fpdf.enums import XPos, YPos
    except Exception as exc:  # pragma: no cover
        raise FileBuildError(f"fpdf2 not available: {exc}") from exc

    pdf = FPDF(unit="mm", format="A4")
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()

    # fpdf2 2.8+ deprecated the implicit ``multi_cell(... ln=1)`` cursor
    # advance — without explicit ``new_x``/``new_y`` the cursor stays
    # at the end of the cell and the next ``multi_cell`` starts with
    # zero horizontal space, raising
    # ``FPDFException: Not enough horizontal space to render a
    # single character``.  Wrap the call so every emit lands at the
    # left margin on the next line.
    def _emit(h: float, text: str) -> None:
        pdf.multi_cell(
            0,
            h,
            text,
            new_x=XPos.LMARGIN,
            new_y=YPos.NEXT,
        )

    # Try DejaVu first (Cyrillic-capable), fall back to Helvetica
    # if the font file isn't on disk — Latin text still renders.
    import os as _os
    import unicodedata as _ud

    dejavu_paths = (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/dejavu/DejaVuSans.ttf",
    )
    font_family = "Helvetica"
    for path in dejavu_paths:
        if _os.path.exists(path):
            pdf.add_font("DejaVu", "", path)
            mono_path = path.replace("DejaVuSans.ttf", "DejaVuSansMono.ttf")
            if _os.path.exists(mono_path):
                pdf.add_font("DejaVuMono", "", mono_path)
            font_family = "DejaVu"
            break

    # When no Unicode font is available we fall back to Helvetica
    # (Latin-1 only). Strip non-Latin characters to NFKD ASCII so the
    # builder still produces a readable PDF instead of crashing — the
    # LLM should ideally pick another format, but a degraded output is
    # better than ``error: build_failed``.
    def _safe(text: str) -> str:
        if font_family == "DejaVu":
            return text
        return _ud.normalize("NFKD", text).encode("latin-1", "replace").decode("latin-1")

    if title:
        pdf.set_font(font_family, size=18)
        _emit(10, _safe(title))
        pdf.ln(2)

    blocks = _parse_markdown(_coerce_text(content))
    for blk in blocks:
        if blk.kind == "h1":
            pdf.set_font(font_family, size=16)
            _emit(8, _safe(blk.text))
            pdf.ln(1)
        elif blk.kind == "h2":
            pdf.set_font(font_family, size=14)
            _emit(7, _safe(blk.text))
            pdf.ln(1)
        elif blk.kind == "h3":
            pdf.set_font(font_family, size=12)
            _emit(6, _safe(blk.text))
            pdf.ln(1)
        elif blk.kind == "p":
            pdf.set_font(font_family, size=11)
            _emit(5.5, _safe(_strip_inline_md(blk.text)))
            pdf.ln(1)
        elif blk.kind == "code":
            mono = "DejaVuMono" if font_family == "DejaVu" else "Courier"
            try:
                pdf.set_font(mono, size=10)
            except Exception:
                pdf.set_font("Courier", size=10)
            for line in (blk.text or "").splitlines():
                _emit(4.5, _safe(line))
            pdf.ln(1)
        elif blk.kind in ("ul", "ol"):
            pdf.set_font(font_family, size=11)
            for idx, it in enumerate(blk.items, start=1):
                marker = f"{idx}." if blk.kind == "ol" else "*"
                _emit(5.5, _safe(f"{marker} {_strip_inline_md(it)}"))
            pdf.ln(1)
        elif blk.kind == "hr":
            pdf.ln(2)
            x1 = pdf.l_margin
            x2 = pdf.w - pdf.r_margin
            y = pdf.get_y()
            pdf.line(x1, y, x2, y)
            pdf.ln(2)

    return bytes(pdf.output())


# --- dispatch ----------------------------------------------------------------


_BUILDERS: dict[str, Any] = {
    "txt": build_txt,
    "md": build_md,
    "markdown": build_md,
    "html": build_html,
    "htm": build_html,
    "json": build_json,
    "csv": build_csv,
    "xml": build_xml,
    "rtf": build_rtf,
    "docx": build_docx,
    "xlsx": build_xlsx,
    "pptx": build_pptx,
    "epub": build_epub,
    "odt": build_odt,
    "pdf": build_pdf,
}

SUPPORTED_FORMATS: tuple[str, ...] = (
    "txt", "md", "html", "json", "csv", "xml", "rtf",
    "docx", "xlsx", "pptx", "epub", "odt", "pdf",
)


def build_file(
    fmt: str,
    *,
    content: Any = None,
    rows: Any = None,
    title: str | None = None,
    author: str | None = None,
    sheet_name: str = "Sheet1",
) -> bytes:
    """Dispatch to the right builder by *fmt* (case-insensitive).

    Accepts only the formats listed in :data:`SUPPORTED_FORMATS`.
    Raises :class:`FileBuildError` on unknown formats / build failures.
    """
    key = (fmt or "").strip().lower().lstrip(".")
    builder = _BUILDERS.get(key)
    if builder is None:
        raise FileBuildError(
            f"unsupported format '{fmt}'. "
            f"supported: {', '.join(SUPPORTED_FORMATS)}"
        )

    try:
        if key == "csv":
            return build_csv(rows if rows is not None else content)
        if key == "xlsx":
            return build_xlsx(
                rows if rows is not None else content,
                sheet_name=sheet_name,
            )
        if key == "html":
            return build_html(content, title=title)
        if key == "epub":
            return build_epub(content, title=title, author=author)
        if key in ("docx", "odt", "pdf", "pptx"):
            return builder(content, title=title)
        return builder(content)
    except FileBuildError:
        raise
    except Exception as exc:  # noqa: BLE001 — surface concrete reason to LLM
        raise FileBuildError(f"{key} build failed: {exc}") from exc


__all__ = [
    "FileBuildError",
    "SUPPORTED_FORMATS",
    "build_file",
    "build_txt",
    "build_md",
    "build_html",
    "build_json",
    "build_csv",
    "build_xml",
    "build_rtf",
    "build_docx",
    "build_xlsx",
    "build_pptx",
    "build_epub",
    "build_odt",
    "build_pdf",
]
