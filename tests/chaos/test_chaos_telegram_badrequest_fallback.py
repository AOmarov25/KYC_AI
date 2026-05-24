"""Chaos scenario 6 — TelegramBadRequest HTML parse failure → plain-text fallback.

Covers two code paths:

Path A — stream_reply._safe_edit (src/kycai/telegram/streaming.py ~line 77)
    edit_text(parse_mode="HTML") raises TelegramBadRequest on first call;
    edit_text(parse_mode=None) is called with the plain body and succeeds.

Path B — StreamingEditor._edit_current (streaming.py ~line 363)
    Same pattern: HTML attempt raises, plain fallback succeeds.

Both paths verify:
- The fallback fires (second call with parse_mode=None).
- The plain-text content of the answer reaches the user (non-empty, no HTML
  parse-mode required).
- The exception is NOT re-raised to the caller.
"""

from __future__ import annotations

from contextlib import suppress
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest

from kycai.telegram.streaming import StreamingEditor

# aiogram's TelegramBadRequest — we fake it in tests so aiogram is not
# required to be installed with a live token.
try:
    from aiogram.exceptions import TelegramBadRequest
except ImportError:
    # Fallback: construct a compatible exception class.
    class TelegramBadRequest(Exception):  # type: ignore[no-redef]
        def __init__(self, method="", message=""):
            super().__init__(message)
            self.method = method


# ── helpers ───────────────────────────────────────────────────────────────────


class _EditLog:
    """Records each edit_text call: (text, parse_mode)."""

    def __init__(self, *, fail_on_html: bool = True) -> None:
        self._fail_on_html = fail_on_html
        self.calls: list[tuple[str, Any]] = []

    async def edit_text(self, text: str, **kwargs: Any) -> None:
        pm = kwargs.get("parse_mode")
        self.calls.append((text, pm))
        if self._fail_on_html and pm == "HTML":
            raise TelegramBadRequest(method="editMessageText", message="can't parse entities")


class _FakeSentMsg:
    def __init__(self, *, fail_on_html: bool = True) -> None:
        self._log = _EditLog(fail_on_html=fail_on_html)
        self.edits = self._log.calls

    async def edit_text(self, text: str, **kwargs: Any) -> None:
        return await self._log.edit_text(text, **kwargs)


class _FakeBot:
    async def send_chat_action(self, *a: Any, **kw: Any) -> None:
        pass


class _FakeMsg:
    def __init__(self, *, fail_on_html: bool = True) -> None:
        self._fail_on_html = fail_on_html
        self._sent: list[_FakeSentMsg] = []
        self.chat = SimpleNamespace(id=1)
        self.bot = _FakeBot()

    async def answer(self, text: str, **kwargs: Any) -> _FakeSentMsg:
        msg = _FakeSentMsg(fail_on_html=self._fail_on_html)
        # Record the initial 'answer' as the first edit.
        msg.edits.append((text, kwargs.get("parse_mode")))
        self._sent.append(msg)
        return msg

    @property
    def sent(self):
        return self._sent


# ── Path B: StreamingEditor._edit_current fallback ───────────────────────────


async def test_streaming_editor_falls_back_to_plain_text_on_bad_request():
    """StreamingEditor._edit_current: HTML raises → plain-text fallback is called.

    The fallback path fires whenever an HTML edit fails. The initial placeholder
    and progress-header edits go through this path too — we assert that at
    least one fallback (parse_mode=None) edit occurs during the lifecycle.
    """
    fake_msg = _FakeMsg(fail_on_html=True)

    editor = StreamingEditor(fake_msg, edit_interval=0.0)
    await editor.start()
    await editor.on_delta("Hello world")
    await editor.finalize("Hello world")

    assert len(fake_msg.sent) == 1
    all_edits = fake_msg.sent[0].edits

    # At least one edit should have parse_mode=None (the fallback).
    fallback_edits = [(t, pm) for (t, pm) in all_edits if pm is None]
    assert fallback_edits, (
        f"Expected at least one plain-text fallback edit, got: {all_edits}"
    )

    # The last edit in the sequence must contain "Hello world"
    # (the finalize() call forces a final flush of the complete text).
    # We check the last fallback edit or the last edit overall.
    last_text, last_pm = all_edits[-1]
    assert "Hello world" in last_text, (
        f"Last edit should contain the answer. Last edit was: {(last_text, last_pm)!r}, "
        f"all edits: {all_edits}"
    )


async def test_streaming_editor_fallback_does_not_raise():
    """_edit_current must never propagate TelegramBadRequest to the caller."""
    fake_msg = _FakeMsg(fail_on_html=True)

    editor = StreamingEditor(fake_msg, edit_interval=0.0)
    await editor.start()

    # Should not raise even though HTML edit always fails.
    await editor.on_delta("content")
    await editor.finalize("content")  # No exception expected.


async def test_streaming_editor_no_fallback_when_html_succeeds():
    """When HTML edit succeeds, no plain-text fallback should be attempted.

    The initial answer() is sent with the placeholder text (no parse_mode),
    but all subsequent _edit_current calls use parse_mode='HTML'. With
    fail_on_html=False the plain fallback should never trigger.
    """
    fake_msg = _FakeMsg(fail_on_html=False)

    editor = StreamingEditor(fake_msg, edit_interval=0.0)
    await editor.start()
    await editor.on_delta("clean text")
    await editor.finalize("clean text")

    all_edits = fake_msg.sent[0].edits
    # The initial answer() placeholder is stored with pm=None (not an edit_text call).
    # All subsequent edit_text calls must use parse_mode="HTML" when it succeeds.
    # Any edit after the first that has parse_mode=None would indicate fallback fired.
    post_start_edits = all_edits[1:]  # skip the initial answer() placeholder
    plain_edits = [(t, pm) for (t, pm) in post_start_edits if pm is None]
    assert plain_edits == [], (
        f"No plain fallback expected when HTML succeeds, got: {plain_edits}"
    )


# ── Path A: stream_reply._safe_edit fallback ─────────────────────────────────


async def test_stream_reply_safe_edit_falls_back_to_plain_text():
    """stream_reply._safe_edit: HTML raises TelegramBadRequest → plain edit fires."""
    # Import locally to avoid circular dependency.
    from kycai.telegram import streaming as _streaming

    edit_calls: list[tuple[str, Any]] = []

    async def _mock_edit(text: str, **kwargs):
        pm = kwargs.get("parse_mode")
        edit_calls.append((text, pm))
        if pm == "HTML":
            raise TelegramBadRequest(method="editMessageText", message="bad html")

    class _FakeSent:
        async def edit_text(self, text: str, **kwargs):
            return await _mock_edit(text, **kwargs)

    class _FakeTgMsg:
        chat = SimpleNamespace(id=1)
        bot = _FakeBot()

        async def answer(self, text: str, **kwargs) -> _FakeSent:
            return _FakeSent()

    async def _stream_gen():
        yield "chunk1 "
        yield "chunk2"

    result = await _streaming.stream_reply(
        _FakeTgMsg(), _stream_gen(), edit_interval=0.0
    )

    assert result  # must return the concatenated text
    # At least one plain-text fallback edit should have occurred.
    plain_calls = [(t, pm) for (t, pm) in edit_calls if pm is None]
    assert plain_calls, (
        f"Expected plain-text fallback calls; all calls were: {edit_calls}"
    )


async def test_stream_reply_returns_full_text_on_fallback():
    """Even in fallback mode the returned string must be the complete text."""
    from kycai.telegram import streaming as _streaming

    class _AlwaysBadHtml:
        async def edit_text(self, text, **kwargs):
            if kwargs.get("parse_mode") == "HTML":
                raise TelegramBadRequest(method="editMessageText", message="bad html")

    class _FakeTgMsg2:
        chat = SimpleNamespace(id=2)
        bot = _FakeBot()

        async def answer(self, text: str, **kwargs):
            return _AlwaysBadHtml()

    async def _gen():
        yield "The "
        yield "answer "
        yield "is here."

    result = await _streaming.stream_reply(
        _FakeTgMsg2(), _gen(), edit_interval=0.0
    )

    assert "The answer is here." in result
