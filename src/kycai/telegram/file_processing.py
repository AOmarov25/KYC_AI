"""Document text extraction for the Telegram media handler.

Cross-platform: Windows / macOS / Linux / Android / iOS file types.
Anything that boils down to text we read; binary media (image / video /
audio) is rejected up-front so the LLM doesn't get garbage.

Supported families
------------------
* PDF
* Office: .docx, .doc (best-effort), .xlsx, .xls, .pptx
* OpenDocument: .odt, .ods, .odp
* Ebooks: .epub, .fb2
* Mail: .eml, .msg
* Notebooks: .ipynb
* Property lists: .plist (binary or XML)
* Subtitles: .srt, .vtt, .ass
* RTF
* SQLite: .sqlite/.db (schema + sample rows)
* Archives: .zip / .tar.* / .7z (file listing + small text extraction)
* Anything that decodes as UTF-8 / UTF-16 / Latin-1 — code, configs,
  Dockerfile, Makefile, ``.gradle``, ``.kts``, ``.plist`` (xml form),
  ``.reg``, ``.desktop``, ``.service``, ``.toml``, ``.yaml``, ``.csv``,
  ``.tsv``, ``.ndjson``, ``.log``, ``.diff``, ``.svg``, ``.tex``,
  ``.bib``, ``.r``, ``.m``, ``.f`` … (the long tail).

Each extractor is defensive — failures return ``None`` and the caller
falls through to the next strategy.
"""

from __future__ import annotations

import io
import json
import os
import sqlite3
import struct
import tempfile
from typing import Final

import structlog

log = structlog.get_logger(__name__)

# ── per-format caps (keep the prompt context budget sane) ──────────────────
PDF_MAX_PAGES: Final[int] = 30
PDF_CHAR_LIMIT: Final[int] = 120_000
DOCX_CHAR_LIMIT: Final[int] = 120_000
PPTX_CHAR_LIMIT: Final[int] = 80_000
RTF_CHAR_LIMIT: Final[int] = 120_000
ODT_CHAR_LIMIT: Final[int] = 120_000
EPUB_CHAR_LIMIT: Final[int] = 200_000
XLSX_SHEET_LIMIT: Final[int] = 10
XLSX_ROW_LIMIT: Final[int] = 30
XLSX_CHAR_LIMIT: Final[int] = 30_000
SQLITE_TABLE_LIMIT: Final[int] = 20
SQLITE_ROW_LIMIT: Final[int] = 5
ARCHIVE_FILE_LIMIT: Final[int] = 50
ARCHIVE_INLINE_TEXT_LIMIT: Final[int] = 8_000
PLAIN_CHAR_LIMIT: Final[int] = 200_000


# Anything we KNOW is binary media gets bounced before extraction.
_REJECT_MIME_PREFIXES: Final[tuple[str, ...]] = (
    "image/",
    "video/",
    "audio/",
    "model/",
    "font/",
)
_REJECT_EXTS: Final[frozenset[str]] = frozenset(
    {
        # images
        "jpg", "jpeg", "png", "gif", "webp", "bmp", "tiff", "tif", "heic",
        "heif", "raw", "psd", "ai", "eps", "ico", "avif",
        # video
        "mp4", "mov", "avi", "mkv", "webm", "flv", "wmv", "m4v", "mpeg",
        "mpg", "3gp", "vob",
        # audio
        "mp3", "wav", "ogg", "oga", "opus", "m4a", "aac", "flac", "wma",
        "aiff", "amr",
        # fonts
        "ttf", "otf", "woff", "woff2", "eot",
        # 3-d / cad
        "stl", "obj", "fbx", "dwg", "dxf",
        # binaries we won't usefully parse
        "exe", "dll", "so", "dylib", "bin", "iso", "dmg", "pkg",
        "deb", "rpm", "apk", "ipa", "appimage", "msi",
    }
)


def _ext(filename: str | None) -> str:
    if not filename:
        return ""
    return os.path.splitext(filename)[1].lstrip(".").lower()


def is_rejected(mime: str | None, filename: str | None) -> bool:
    if mime:
        for p in _REJECT_MIME_PREFIXES:
            if mime.startswith(p):
                return True
    if _ext(filename) in _REJECT_EXTS:
        return True
    return False


# ── individual extractors ──────────────────────────────────────────────────


def extract_pdf_text(data: bytes) -> str | None:
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        parts: list[str] = []
        for page in reader.pages[:PDF_MAX_PAGES]:
            text = page.extract_text() or ""
            if text.strip():
                parts.append(text)
        if not parts:
            return None
        return "\n\n".join(parts)[:PDF_CHAR_LIMIT]
    except Exception as exc:  # pragma: no cover - defensive
        log.warning("pdf_extract_failed", error=str(exc))
        return None


def extract_xlsx_text(data: bytes) -> str | None:
    try:
        from openpyxl import load_workbook

        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        parts: list[str] = []
        for name in wb.sheetnames[:XLSX_SHEET_LIMIT]:
            ws = wb[name]
            rows = list(ws.iter_rows(max_row=XLSX_ROW_LIMIT, values_only=True))
            if not rows:
                parts.append(f"Sheet: {name} (empty)")
                continue
            header = " | ".join(str(c) for c in rows[0])
            sample = "\n".join(
                " | ".join(str(c) for c in r) for r in rows[1:6]
            )
            parts.append(f"Sheet: {name}\nColumns: {header}\nSample:\n{sample}")
        wb.close()
        if not parts:
            return None
        return "\n\n".join(parts)[:XLSX_CHAR_LIMIT]
    except Exception as exc:  # pragma: no cover
        log.warning("xlsx_extract_failed", error=str(exc))
        return None


def extract_xls_text(data: bytes) -> str | None:
    """Legacy .xls (BIFF). Best-effort summary."""
    try:
        import xlrd  # type: ignore[import-untyped]

        wb = xlrd.open_workbook(file_contents=data)
        parts: list[str] = []
        for name in wb.sheet_names()[:XLSX_SHEET_LIMIT]:
            ws = wb.sheet_by_name(name)
            rows: list[list[str]] = []
            for r in range(min(ws.nrows, XLSX_ROW_LIMIT)):
                rows.append([str(ws.cell_value(r, c)) for c in range(ws.ncols)])
            if not rows:
                parts.append(f"Sheet: {name} (empty)")
                continue
            header = " | ".join(rows[0])
            sample = "\n".join(" | ".join(r) for r in rows[1:6])
            parts.append(f"Sheet: {name}\nColumns: {header}\nSample:\n{sample}")
        if not parts:
            return None
        return "\n\n".join(parts)[:XLSX_CHAR_LIMIT]
    except Exception as exc:  # pragma: no cover
        log.warning("xls_extract_failed", error=str(exc))
        return None


def extract_docx_text(data: bytes) -> str | None:
    try:
        from docx import Document  # type: ignore[import-untyped]

        doc = Document(io.BytesIO(data))
        parts: list[str] = [p.text for p in doc.paragraphs if p.text.strip()]
        for tbl in doc.tables:
            for row in tbl.rows:
                cells = [c.text.strip() for c in row.cells]
                if any(cells):
                    parts.append(" | ".join(cells))
        text = "\n".join(parts).strip()
        return text[:DOCX_CHAR_LIMIT] if text else None
    except Exception as exc:  # pragma: no cover
        log.warning("docx_extract_failed", error=str(exc))
        return None


def extract_doc_text(data: bytes) -> str | None:
    """Legacy .doc (Word 97-2003). Crude OLE2 best-effort."""
    try:
        import re

        # Strip non-printable; cheap-and-cheerful — will salvage prose
        # paragraphs but won't preserve formatting.
        decoded = data.decode("latin-1", errors="ignore")
        cleaned = re.sub(r"[^\x09\x0a\x0d\x20-\x7e -￿]+", " ", decoded)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        return cleaned[:DOCX_CHAR_LIMIT] if len(cleaned) > 64 else None
    except Exception as exc:  # pragma: no cover
        log.warning("doc_extract_failed", error=str(exc))
        return None


def extract_pptx_text(data: bytes) -> str | None:
    try:
        from pptx import Presentation  # type: ignore[import-untyped]

        prs = Presentation(io.BytesIO(data))
        parts: list[str] = []
        for i, slide in enumerate(prs.slides, 1):
            slide_chunks: list[str] = [f"--- Slide {i} ---"]
            for shape in slide.shapes:
                if not shape.has_text_frame:
                    continue
                for para in shape.text_frame.paragraphs:
                    text = "".join(run.text for run in para.runs).strip()
                    if text:
                        slide_chunks.append(text)
            parts.append("\n".join(slide_chunks))
        text = "\n\n".join(parts).strip()
        return text[:PPTX_CHAR_LIMIT] if text else None
    except Exception as exc:  # pragma: no cover
        log.warning("pptx_extract_failed", error=str(exc))
        return None


def extract_rtf_text(data: bytes) -> str | None:
    try:
        from striprtf.striprtf import rtf_to_text  # type: ignore[import-untyped]

        raw = data.decode("utf-8", errors="replace")
        text = rtf_to_text(raw, errors="ignore").strip()
        return text[:RTF_CHAR_LIMIT] if text else None
    except Exception as exc:  # pragma: no cover
        log.warning("rtf_extract_failed", error=str(exc))
        return None


def extract_odf_text(data: bytes) -> str | None:
    """OpenDocument: .odt (text), .ods (spreadsheet), .odp (presentation)."""
    try:
        from odf.opendocument import load  # type: ignore[import-untyped]
        from odf.text import P  # type: ignore[import-untyped]

        doc = load(io.BytesIO(data))
        paras = doc.getElementsByType(P)
        parts: list[str] = []
        for p in paras:
            t = "".join(
                node.data for node in p.childNodes if hasattr(node, "data")
            ).strip()
            if t:
                parts.append(t)
        text = "\n".join(parts).strip()
        return text[:ODT_CHAR_LIMIT] if text else None
    except Exception as exc:  # pragma: no cover
        log.warning("odf_extract_failed", error=str(exc))
        return None


def extract_epub_text(data: bytes) -> str | None:
    try:
        from ebooklib import epub  # type: ignore[import-untyped]
        from ebooklib import ITEM_DOCUMENT  # type: ignore[import-untyped]
        from bs4 import BeautifulSoup

        with tempfile.NamedTemporaryFile(suffix=".epub", delete=False) as tmp:
            tmp.write(data)
            tmp_path = tmp.name
        try:
            book = epub.read_epub(tmp_path)
            parts: list[str] = []
            title = book.get_metadata("DC", "title")
            if title:
                parts.append(f"Title: {title[0][0]}")
            authors = book.get_metadata("DC", "creator")
            if authors:
                parts.append(f"Author: {', '.join(a[0] for a in authors)}")
            for item in book.get_items_of_type(ITEM_DOCUMENT):
                soup = BeautifulSoup(item.get_content(), "html.parser")
                text = soup.get_text(separator="\n").strip()
                if text:
                    parts.append(text)
            text = "\n\n".join(parts).strip()
            return text[:EPUB_CHAR_LIMIT] if text else None
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    except Exception as exc:  # pragma: no cover
        log.warning("epub_extract_failed", error=str(exc))
        return None


def extract_fb2_text(data: bytes) -> str | None:
    try:
        from bs4 import BeautifulSoup

        # FB2 may be a bare XML or a single-file zip (.fb2.zip).
        if data[:4] == b"PK\x03\x04":
            import zipfile

            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                for name in zf.namelist():
                    if name.lower().endswith(".fb2"):
                        data = zf.read(name)
                        break
        soup = BeautifulSoup(data, "xml")
        bodies = soup.find_all("body")
        parts: list[str] = []
        title = soup.find("book-title")
        if title:
            parts.append(f"Title: {title.get_text(strip=True)}")
        for b in bodies:
            parts.append(b.get_text(separator="\n").strip())
        text = "\n\n".join(parts).strip()
        return text[:EPUB_CHAR_LIMIT] if text else None
    except Exception as exc:  # pragma: no cover
        log.warning("fb2_extract_failed", error=str(exc))
        return None


def extract_eml_text(data: bytes) -> str | None:
    try:
        from email import policy
        from email.parser import BytesParser

        msg = BytesParser(policy=policy.default).parsebytes(data)
        parts = [
            f"From: {msg.get('From', '')}",
            f"To: {msg.get('To', '')}",
            f"Subject: {msg.get('Subject', '')}",
            f"Date: {msg.get('Date', '')}",
            "",
        ]
        if msg.is_multipart():
            for part in msg.walk():
                ctype = part.get_content_type()
                if ctype == "text/plain":
                    body = part.get_content()
                    parts.append(body)
                elif ctype == "text/html" and not any(
                    p.startswith("Content-Type") for p in parts
                ):
                    from bs4 import BeautifulSoup

                    soup = BeautifulSoup(part.get_content(), "html.parser")
                    parts.append(soup.get_text(separator="\n"))
        else:
            try:
                parts.append(msg.get_content())
            except Exception:
                parts.append(msg.get_payload(decode=True).decode(errors="replace"))
        text = "\n".join(str(p) for p in parts).strip()
        return text[:PLAIN_CHAR_LIMIT] if text else None
    except Exception as exc:  # pragma: no cover
        log.warning("eml_extract_failed", error=str(exc))
        return None


def extract_msg_text(data: bytes) -> str | None:
    try:
        import extract_msg  # type: ignore[import-untyped]

        with tempfile.NamedTemporaryFile(suffix=".msg", delete=False) as tmp:
            tmp.write(data)
            tmp_path = tmp.name
        try:
            m = extract_msg.Message(tmp_path)
            parts = [
                f"From: {m.sender or ''}",
                f"To: {m.to or ''}",
                f"Subject: {m.subject or ''}",
                f"Date: {m.date or ''}",
                "",
                m.body or "",
            ]
            text = "\n".join(parts).strip()
            return text[:PLAIN_CHAR_LIMIT] if text else None
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    except Exception as exc:  # pragma: no cover
        log.warning("msg_extract_failed", error=str(exc))
        return None


def extract_ipynb_text(data: bytes) -> str | None:
    try:
        nb = json.loads(data.decode("utf-8", errors="replace"))
        parts: list[str] = []
        for cell in nb.get("cells", []):
            ctype = cell.get("cell_type")
            src = cell.get("source", "")
            if isinstance(src, list):
                src = "".join(src)
            src = src.rstrip()
            if not src:
                continue
            if ctype == "code":
                parts.append(f"```python\n{src}\n```")
            else:  # markdown / raw
                parts.append(src)
        text = "\n\n".join(parts).strip()
        return text[:PLAIN_CHAR_LIMIT] if text else None
    except Exception as exc:  # pragma: no cover
        log.warning("ipynb_extract_failed", error=str(exc))
        return None


def extract_plist_text(data: bytes) -> str | None:
    try:
        import plistlib

        obj = plistlib.loads(data)
        return json.dumps(obj, ensure_ascii=False, indent=2, default=str)[
            :PLAIN_CHAR_LIMIT
        ]
    except Exception as exc:  # pragma: no cover
        log.warning("plist_extract_failed", error=str(exc))
        return None


def extract_sqlite_text(data: bytes) -> str | None:
    """Schema + per-table sample rows summary."""
    try:
        with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as tmp:
            tmp.write(data)
            tmp_path = tmp.name
        try:
            con = sqlite3.connect(f"file:{tmp_path}?mode=ro", uri=True)
            cur = con.cursor()
            cur.execute(
                "SELECT name, sql FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%' LIMIT ?",
                (SQLITE_TABLE_LIMIT,),
            )
            rows = cur.fetchall()
            parts: list[str] = []
            for name, sql in rows:
                parts.append(f"-- table: {name}\n{sql or ''};")
                try:
                    samp = cur.execute(
                        f"SELECT * FROM {name} LIMIT ?", (SQLITE_ROW_LIMIT,)
                    ).fetchall()
                    if samp:
                        cols = [d[0] for d in cur.description or []]
                        parts.append("Columns: " + " | ".join(cols))
                        for r in samp:
                            parts.append(" | ".join(str(c) for c in r))
                except Exception:
                    pass
                parts.append("")
            con.close()
            return "\n".join(parts)[:PLAIN_CHAR_LIMIT] if parts else None
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    except Exception as exc:  # pragma: no cover
        log.warning("sqlite_extract_failed", error=str(exc))
        return None


def extract_archive_text(data: bytes, ext: str) -> str | None:
    """List archive contents + try to peek at the first few text files."""
    try:
        import zipfile
        import tarfile

        members: list[str] = []
        bodies: list[str] = []

        if ext == "zip" or data[:4] == b"PK\x03\x04":
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                names = zf.namelist()[:ARCHIVE_FILE_LIMIT]
                members = list(names)
                for n in names:
                    if zf.getinfo(n).file_size > ARCHIVE_INLINE_TEXT_LIMIT:
                        continue
                    with zf.open(n) as fh:
                        chunk = fh.read(ARCHIVE_INLINE_TEXT_LIMIT)
                    text = _maybe_text(chunk)
                    if text:
                        bodies.append(f"\n--- {n} ---\n{text}")
        elif ext in ("tar", "gz", "tgz", "bz2", "tbz", "xz", "txz"):
            with tarfile.open(fileobj=io.BytesIO(data)) as tf:
                names = tf.getnames()[:ARCHIVE_FILE_LIMIT]
                members = list(names)
                for n in names:
                    info = tf.getmember(n)
                    if not info.isfile() or info.size > ARCHIVE_INLINE_TEXT_LIMIT:
                        continue
                    fh = tf.extractfile(info)
                    if fh is None:
                        continue
                    chunk = fh.read(ARCHIVE_INLINE_TEXT_LIMIT)
                    text = _maybe_text(chunk)
                    if text:
                        bodies.append(f"\n--- {n} ---\n{text}")
        else:
            return None
        out = "Archive contents:\n" + "\n".join(f"  {m}" for m in members)
        if bodies:
            out += "\n\nText previews:\n" + "\n".join(bodies)
        return out[:PLAIN_CHAR_LIMIT]
    except Exception as exc:  # pragma: no cover
        log.warning("archive_extract_failed", error=str(exc))
        return None


# ── plain-text fallback ────────────────────────────────────────────────────


def _maybe_text(data: bytes) -> str | None:
    """Best-effort decode. Returns None if the blob is mostly binary."""
    if not data:
        return None
    # BOM check
    for bom, enc in (
        (b"\xef\xbb\xbf", "utf-8"),
        (b"\xff\xfe", "utf-16-le"),
        (b"\xfe\xff", "utf-16-be"),
    ):
        if data.startswith(bom):
            try:
                return data.decode(enc, errors="replace")
            except Exception:
                pass
    # NUL-byte sniff: real text rarely has NULs
    nul_ratio = data.count(b"\x00") / max(len(data), 1)
    if nul_ratio > 0.01:
        return None
    # Try UTF-8, fall back to latin-1
    for enc in ("utf-8", "utf-16", "cp1251", "cp1252", "latin-1"):
        try:
            text = data.decode(enc)
            return text
        except (UnicodeDecodeError, UnicodeError):
            continue
    return None


def extract_plain_text(data: bytes) -> str | None:
    text = _maybe_text(data)
    if not text:
        return None
    text = text.strip()
    return text[:PLAIN_CHAR_LIMIT] if text else None


# ── extension → extractor table ────────────────────────────────────────────


_EXT_HANDLERS: Final[dict[str, callable]] = {  # type: ignore[type-arg]
    "pdf": extract_pdf_text,
    "docx": extract_docx_text,
    "doc": extract_doc_text,
    "xlsx": extract_xlsx_text,
    "xlsm": extract_xlsx_text,
    "xls": extract_xls_text,
    "pptx": extract_pptx_text,
    "rtf": extract_rtf_text,
    "odt": extract_odf_text,
    "ods": extract_odf_text,
    "odp": extract_odf_text,
    "epub": extract_epub_text,
    "fb2": extract_fb2_text,
    "eml": extract_eml_text,
    "msg": extract_msg_text,
    "ipynb": extract_ipynb_text,
    "plist": extract_plist_text,
    "sqlite": extract_sqlite_text,
    "sqlite3": extract_sqlite_text,
    "db": extract_sqlite_text,
}


def is_supported_mime(mime: str | None, filename: str | None = None) -> bool:
    """Should the upload pipeline accept this file?

    Reject media outright; otherwise we'll try each strategy in
    :func:`dispatch_extract` so this is the gate, not an exhaustive list.
    """
    if is_rejected(mime, filename):
        return False
    return True


def dispatch_extract(
    mime: str | None, data: bytes, filename: str | None = None
) -> str | None:
    """Pick the best extractor for *data* and return text.

    Strategy:
      1. Reject media (image/video/audio/font/binary).
      2. Try the extension-specific handler.
      3. Try archive handler if it sniffs as zip/tar.
      4. Fallback to plain-text decode (handles all the long-tail
         code/config/log/Markup formats).
    """
    if is_rejected(mime, filename):
        return None

    ext = _ext(filename)

    handler = _EXT_HANDLERS.get(ext)
    if handler is not None:
        out = handler(data)
        if out:
            return out

    # archive sniff (zip starts with PK..., tar magic varies)
    if ext in ("zip", "tar", "gz", "tgz", "bz2", "tbz", "xz", "txz"):
        out = extract_archive_text(data, ext)
        if out:
            return out
    elif data[:4] == b"PK\x03\x04" and ext not in (
        "docx", "xlsx", "xlsm", "pptx", "odt", "ods", "odp", "epub", "jar",
        "war", "apk", "ipa",
    ):
        # Generic zip not handled by a richer extractor → list contents.
        out = extract_archive_text(data, "zip")
        if out:
            return out

    # MIME-based fallback (some clients send unknown filename).
    if mime == "application/pdf":
        return extract_pdf_text(data)
    if mime in {
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/vnd.ms-excel",
    }:
        return extract_xlsx_text(data) or extract_xls_text(data)
    if mime == "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
        return extract_docx_text(data)
    if mime == "application/vnd.openxmlformats-officedocument.presentationml.presentation":
        return extract_pptx_text(data)
    if mime in {"text/rtf", "application/rtf"}:
        return extract_rtf_text(data)
    if mime == "application/epub+zip":
        return extract_epub_text(data)
    if mime in {"message/rfc822"}:
        return extract_eml_text(data)

    # Last resort — anything that decodes as text. Catches the entire
    # code / config / log long tail (.py / .js / .go / Dockerfile /
    # Makefile / .yaml / .toml / .gradle / .kts / .desktop / .service /
    # .reg / .ini / .conf / .strings / .srt / .vtt / .tex / .diff …)
    return extract_plain_text(data)
