"""Unit tests for kycai.tools.crawl4ai_client (Phase 7A 3/8)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from kycai.tools.crawl4ai_client import Crawl4AIError, fetch_markdown


def _fake_resp(status: int, payload: dict | None = None) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status
    resp.json = MagicMock(return_value=payload or {})
    return resp


class _StubClient:
    """Minimal async context-manager stand-in for httpx.AsyncClient.

    ``post_impl(endpoint, json)`` can raise or return an httpx-shaped
    response. ``calls`` records every invocation for assertions.
    """

    def __init__(self, *responses) -> None:
        self._responses = list(responses)
        self.calls: list[tuple[str, dict]] = []

    async def __aenter__(self) -> "_StubClient":
        return self

    async def __aexit__(self, *_exc) -> None:  # noqa: ANN401
        return None

    async def post(self, endpoint: str, *, json: dict) -> MagicMock:
        self.calls.append((endpoint, json))
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


async def test_fetch_markdown_happy_path(monkeypatch: pytest.MonkeyPatch) -> None:
    stub = _StubClient(_fake_resp(200, {"markdown": "# Hello\n\nBody text.", "success": True}))
    monkeypatch.setattr("kycai.tools.crawl4ai_client.httpx.AsyncClient", lambda **_k: stub)

    out = await fetch_markdown("https://example.com/foo")
    assert out.startswith("# Hello")
    assert stub.calls[0][0].endswith("/md")
    assert stub.calls[0][1] == {"url": "https://example.com/foo"}


async def test_fetch_markdown_retries_on_network_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub = _StubClient(
        httpx.ConnectTimeout("first attempt times out"),
        _fake_resp(200, {"markdown": "recovered body"}),
    )
    monkeypatch.setattr("kycai.tools.crawl4ai_client.httpx.AsyncClient", lambda **_k: stub)
    monkeypatch.setattr("kycai.tools.crawl4ai_client.asyncio.sleep", AsyncMock())

    out = await fetch_markdown("https://example.com/x")
    assert out == "recovered body"
    assert len(stub.calls) == 2


async def test_fetch_markdown_raises_after_two_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub = _StubClient(
        httpx.ConnectTimeout("first"),
        httpx.ReadTimeout("second"),
    )
    monkeypatch.setattr("kycai.tools.crawl4ai_client.httpx.AsyncClient", lambda **_k: stub)
    monkeypatch.setattr("kycai.tools.crawl4ai_client.asyncio.sleep", AsyncMock())

    with pytest.raises(Crawl4AIError) as exc_info:
        await fetch_markdown("https://example.com/y")
    assert "2 attempts" in str(exc_info.value)
    assert len(stub.calls) == 2


async def test_fetch_markdown_raises_on_empty_markdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub = _StubClient(
        _fake_resp(200, {"markdown": "", "success": True}),
        _fake_resp(200, {"markdown": "   ", "success": True}),
    )
    monkeypatch.setattr("kycai.tools.crawl4ai_client.httpx.AsyncClient", lambda **_k: stub)
    monkeypatch.setattr("kycai.tools.crawl4ai_client.asyncio.sleep", AsyncMock())

    with pytest.raises(Crawl4AIError):
        await fetch_markdown("https://example.com/z")


async def test_fetch_markdown_handles_nested_markdown_dict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Some crawl4ai versions return markdown as {raw_markdown: ...}."""
    payload = {"markdown": {"raw_markdown": "# From nested"}, "success": True}
    stub = _StubClient(_fake_resp(200, payload))
    monkeypatch.setattr("kycai.tools.crawl4ai_client.httpx.AsyncClient", lambda **_k: stub)

    out = await fetch_markdown("https://example.com/nested")
    assert out == "# From nested"


async def test_fetch_markdown_raises_on_http_5xx(monkeypatch: pytest.MonkeyPatch) -> None:
    stub = _StubClient(
        _fake_resp(502),
        _fake_resp(503),
    )
    monkeypatch.setattr("kycai.tools.crawl4ai_client.httpx.AsyncClient", lambda **_k: stub)
    monkeypatch.setattr("kycai.tools.crawl4ai_client.asyncio.sleep", AsyncMock())

    with pytest.raises(Crawl4AIError):
        await fetch_markdown("https://example.com/500")
