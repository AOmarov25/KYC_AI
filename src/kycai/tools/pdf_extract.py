"""PDF text extraction for ``web_fetch`` (Wave 2, 2026-04-27).

Some authoritative sources serve content as PDF (research papers,
government docs, industry reports). Without a PDF tier the cascade
fails on these and the LLM gets nothing. This module bridges the
gap with ``pypdf`` (already in pyproject.toml).

Usage
-----

``extract_pdf_text(pdf_bytes)`` returns a markdown-flavoured string
suitable for the same downstream pipeline as the HTML tiers (LLM
context, vault_ingest, summarisation). Empty / encrypted /
malformed PDFs return empty string — caller treats as
``FetchUnavailable``.

Design notes
------------

* No JS rendering — pypdf reads the embedded text layer. PDFs
  produced from scanned images won't yield text; that needs OCR
  (``kyc-ocr`` PaddleOCR) which is a different code path.
* No layout reconstruction — page boundaries are preserved with a
  ``\f`` form-feed separator so callers that care about
  pagination can split. Tables come out best-effort.
* Page cap: 200 pages. Most papers are <50; the cap protects
  against pathological 10 000-page PDFs that would exhaust memory.
* Output is plain text (no HTML escapes); appending it to a
  markdown context just works.
"""

from __future__ import annotations

import io
from typing import Final

import structlog

log = structlog.get_logger(__name__)


# Hard cap so a 10 000-page PDF doesn't crash the bot.
_MAX_PAGES: Final[int] = 200

# Cap on extracted text per page — some PDFs have tens of MB of
# embedded text that we don't want to dump into the LLM context.
_MAX_CHARS_PER_PAGE: Final[int] = 20_000


def extract_pdf_text(pdf_bytes: bytes) -> str:
    """Extract plain text from a PDF blob.

    Returns an empty string on any failure (encrypted, malformed,
    image-only, etc.). The caller distinguishes "empty PDF" from
    "extractable text" by length.
    """
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        log.warning("pdf.pypdf_unavailable", error=str(exc))
        return ""

    if not pdf_bytes:
        return ""

    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
    except Exception as exc:  # noqa: BLE001
        log.info("pdf.read_failed", error=str(exc), bytes=len(pdf_bytes))
        return ""

    if reader.is_encrypted:
        # We don't carry passwords. Empty try at default, then bail.
        try:
            ok = reader.decrypt("")
        except Exception:  # noqa: BLE001
            ok = False
        if not ok:
            log.info("pdf.encrypted", bytes=len(pdf_bytes))
            return ""

    pages_text: list[str] = []
    page_count = min(len(reader.pages), _MAX_PAGES)
    for idx in range(page_count):
        try:
            text = reader.pages[idx].extract_text() or ""
        except Exception as exc:  # noqa: BLE001
            log.info("pdf.page_failed", page=idx, error=str(exc))
            continue
        text = text.strip()
        if not text:
            continue
        if len(text) > _MAX_CHARS_PER_PAGE:
            text = text[:_MAX_CHARS_PER_PAGE] + " …(truncated)"
        pages_text.append(text)

    if not pages_text:
        return ""

    body = "\n\n\f\n\n".join(pages_text)
    log.info(
        "pdf.extracted",
        bytes=len(pdf_bytes),
        pages_total=len(reader.pages),
        pages_with_text=len(pages_text),
        chars=len(body),
    )
    return body


__all__ = ["extract_pdf_text"]
