"""Unit tests for kycai.tools.readerlm_client (Phase 7A 4/8)."""

from __future__ import annotations

from unittest.mock import MagicMock

import httpx
import pytest

from kycai.tools.readerlm_client import ReaderLMError, html_to_markdown


def _fake_resp(status: int, payload: dict | None = None) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status
    resp.json = MagicMock(return_value=payload or {})
    return resp


class _StubClient:
    def __init__(self, response_or_exc) -> None:
        self._item = response_or_exc
        self.calls: list[tuple[str, dict]] = []

    async def __aenter__(self) -> "_StubClient":
        return self

    async def __aexit__(self, *_exc) -> None:  # noqa: ANN401
        return None

    async def post(self, endpoint: str, *, json: dict) -> MagicMock:
        self.calls.append((endpoint, json))
        if isinstance(self._item, Exception):
            raise self._item
        return self._item


def _ok_payload(md: str) -> dict:
    return {"choices": [{"message": {"role": "assistant", "content": md}}]}


async def test_html_to_markdown_happy_path(monkeypatch: pytest.MonkeyPatch) -> None:
    stub = _StubClient(_fake_resp(200, _ok_payload("# Clean\n\nBody")))
    monkeypatch.setattr("kycai.tools.readerlm_client.httpx.AsyncClient", lambda **_k: stub)

    out = await html_to_markdown("<html><body><h1>Clean</h1><p>Body</p></body></html>")
    assert out.startswith("# Clean")
    # Endpoint and model alias correctly assembled.
    assert stub.calls[0][0].endswith("/v1/chat/completions")
    assert stub.calls[0][1]["model"] == "readerlm"
    assert stub.calls[0][1]["temperature"] == 0.0


async def test_html_to_markdown_passes_raw_html_as_user_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Per Jina model card, HTML goes in the user message with no prefix."""
    stub = _StubClient(_fake_resp(200, _ok_payload("x")))
    monkeypatch.setattr("kycai.tools.readerlm_client.httpx.AsyncClient", lambda **_k: stub)

    await html_to_markdown("<html>raw</html>")

    sent_messages = stub.calls[0][1]["messages"]
    assert len(sent_messages) == 1
    assert sent_messages[0]["role"] == "user"
    assert sent_messages[0]["content"] == "<html>raw</html>"


async def test_html_to_markdown_raises_on_http_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub = _StubClient(httpx.ConnectTimeout("readerlm unreachable"))
    monkeypatch.setattr("kycai.tools.readerlm_client.httpx.AsyncClient", lambda **_k: stub)

    with pytest.raises(ReaderLMError) as exc_info:
        await html_to_markdown("<html/>")
    assert "readerlm http error" in str(exc_info.value)


async def test_html_to_markdown_raises_on_non_2xx(monkeypatch: pytest.MonkeyPatch) -> None:
    stub = _StubClient(_fake_resp(503))
    monkeypatch.setattr("kycai.tools.readerlm_client.httpx.AsyncClient", lambda **_k: stub)

    with pytest.raises(ReaderLMError) as exc_info:
        await html_to_markdown("<html/>")
    assert "503" in str(exc_info.value)


async def test_html_to_markdown_raises_on_empty_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub = _StubClient(_fake_resp(200, _ok_payload("   ")))
    monkeypatch.setattr("kycai.tools.readerlm_client.httpx.AsyncClient", lambda **_k: stub)

    with pytest.raises(ReaderLMError) as exc_info:
        await html_to_markdown("<html/>")
    assert "empty" in str(exc_info.value).lower()


async def test_html_to_markdown_raises_on_no_choices(monkeypatch: pytest.MonkeyPatch) -> None:
    stub = _StubClient(_fake_resp(200, {"choices": []}))
    monkeypatch.setattr("kycai.tools.readerlm_client.httpx.AsyncClient", lambda **_k: stub)

    with pytest.raises(ReaderLMError):
        await html_to_markdown("<html/>")
