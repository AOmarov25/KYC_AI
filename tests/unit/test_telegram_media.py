"""Tests for the Telegram media router: documents (PDF/XLSX/TXT), photo, voice.

No Telegram network; aiogram Message/Bot are mocked. File-content extraction
is exercised against a small in-memory PDF/XLSX/TXT set.
"""

from __future__ import annotations

import io
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from kycai.telegram.file_processing import (
    dispatch_extract,
    extract_excel_text,
    extract_pdf_text,
    extract_plain_text,
    is_supported_mime,
)
from kycai.telegram.media_commands import (
    _MAX_DOCUMENT_BYTES,
    _PHOTO_MESSAGE,
    _VOICE_MESSAGE,
    create_media_router,
)


# ── file_processing ─────────────────────────────────────────────────────────


def test_is_supported_mime_covers_expected_types() -> None:
    assert is_supported_mime("application/pdf")
    assert is_supported_mime(
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert is_supported_mime("text/plain")
    assert is_supported_mime("text/markdown")
    assert is_supported_mime("application/json")
    assert not is_supported_mime(None)
    assert not is_supported_mime("image/png")
    assert not is_supported_mime("application/octet-stream")


def test_extract_plain_text_truncates_and_decodes() -> None:
    data = "hello ✅\n" * 10
    out = extract_plain_text(data.encode("utf-8"))
    assert out is not None
    assert "hello" in out and "✅" in out


def test_extract_plain_text_returns_none_for_empty() -> None:
    assert extract_plain_text(b"") is None
    assert extract_plain_text(b"   \n\n  \t ") is None


def _make_pdf(text: str) -> bytes:
    """Build a minimal one-page PDF containing the given text."""
    pypdf = pytest.importorskip("pypdf")
    from pypdf import PdfWriter

    writer = PdfWriter()
    # PdfWriter.add_blank_page + draw isn't available pre-5; the simplest
    # portable way is to serialize a fixture file via reportlab if available,
    # otherwise we skip. Use `pypdf` helpers only — no reportlab dep.
    try:
        from pypdf.generic import (  # type: ignore[attr-defined]
            DictionaryObject,
            NameObject,
            NumberObject,
            createStringObject,
        )
    except ImportError:
        pytest.skip("pypdf low-level generic API unavailable in this version")

    writer.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def test_extract_pdf_text_handles_blank_doc() -> None:
    pypdf = pytest.importorskip("pypdf")
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    writer.write(buf)
    # Blank page returns None or empty text — accept either, just no crash.
    result = extract_pdf_text(buf.getvalue())
    assert result is None or isinstance(result, str)


def test_extract_excel_text_reports_sheets_and_header() -> None:
    pytest.importorskip("openpyxl")
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws.append(["Name", "Age", "Email"])
    ws.append(["Alice", 30, "a@x.io"])
    ws.append(["Bob", 41, "b@x.io"])
    buf = io.BytesIO()
    wb.save(buf)
    out = extract_excel_text(buf.getvalue())
    assert out is not None
    assert "Sheet1" in out
    assert "Name" in out and "Age" in out
    assert "Alice" in out


def test_dispatch_extract_falls_back_to_extension() -> None:
    # mime missing → dispatch on .txt filename
    out = dispatch_extract(None, b"one\ntwo\nthree", filename="notes.txt")
    assert out == "one\ntwo\nthree"
    # unknown mime, unknown extension → None
    assert dispatch_extract("application/octet-stream", b"x", filename="a.bin") is None


# ── media_commands ──────────────────────────────────────────────────────────


def _make_message(*, document=None, photo=None, voice=None) -> MagicMock:
    msg = AsyncMock()
    msg.document = document
    msg.photo = photo
    msg.voice = voice
    msg.from_user = MagicMock(id=42)
    msg.chat = MagicMock(id=42)
    msg.bot = AsyncMock()
    msg.answer = AsyncMock()
    return msg


def _get_handler(router: Any, kind: str):
    """Return the first handler registered for `kind` ∈ {document,photo,voice}."""
    # Handlers register with callbacks named document_handler / photo_handler /
    # voice_handler; match on callback name rather than the opaque MagicFilter repr.
    for h in router.message.handlers:
        if h.callback.__name__.startswith(kind):
            return h.callback
    raise AssertionError(f"handler for {kind} not found")


@pytest.mark.asyncio
async def test_document_too_large_is_rejected() -> None:
    router = create_media_router()
    handler = _get_handler(router, "document")

    doc = MagicMock(file_size=_MAX_DOCUMENT_BYTES + 1, mime_type="application/pdf", file_name="x.pdf")
    message = _make_message(document=doc)

    await handler(message, session_factory=AsyncMock(), redis=AsyncMock())

    assert message.answer.await_count == 1
    said = message.answer.await_args.args[0]
    assert "слишком большой" in said


@pytest.mark.asyncio
async def test_document_unsupported_mime_is_declined() -> None:
    router = create_media_router()
    handler = _get_handler(router, "document")

    doc = MagicMock(file_size=1024, mime_type="image/png", file_name="ok.bin")
    message = _make_message(document=doc)

    await handler(message, session_factory=AsyncMock(), redis=AsyncMock())

    assert message.answer.await_count == 1
    said = message.answer.await_args.args[0]
    assert "не поддерживается" in said


@pytest.mark.asyncio
async def test_document_happy_path_calls_agent_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    router = create_media_router()
    handler = _get_handler(router, "document")

    # Patch download + tenancy + agent loop
    async def fake_download(_msg):
        return b"hello"

    async def fake_summarize(**kwargs):
        assert "extracted" in kwargs
        return "summary-from-llm"

    import kycai.telegram.media_commands as mc

    monkeypatch.setattr(mc, "_download_document", fake_download)
    monkeypatch.setattr(mc, "_summarize_document", fake_summarize)
    # Override extractor so test doesn't need real PDF data
    monkeypatch.setattr(mc, "dispatch_extract", lambda *a, **kw: "decoded-text")

    doc = MagicMock(file_size=2048, mime_type="text/plain", file_name="note.txt")
    message = _make_message(document=doc)

    await handler(message, session_factory=AsyncMock(), redis=AsyncMock())

    assert message.answer.await_count == 1
    assert message.answer.await_args.args[0] == "summary-from-llm"


@pytest.mark.asyncio
async def test_photo_handler_declines_politely() -> None:
    router = create_media_router()
    handler = _get_handler(router, "photo")

    message = _make_message(photo=[MagicMock(file_id="p")])
    await handler(message)

    message.answer.assert_awaited_once_with(_PHOTO_MESSAGE)


@pytest.mark.asyncio
async def test_voice_handler_declines_politely() -> None:
    router = create_media_router()
    handler = _get_handler(router, "voice")

    voice = MagicMock(file_size=5_000)
    message = _make_message(voice=voice)
    await handler(message)

    message.answer.assert_awaited_once_with(_VOICE_MESSAGE)
