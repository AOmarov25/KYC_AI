"""Tests for ``kycai.integrations.box.BoxAdapter``."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from kycai.integrations.box import BoxAdapter
from kycai.integrations.provider_base import IntegrationUnavailable
from kycai.integrations.provider_configs import get_provider_config


def _adapter(client: httpx.AsyncClient) -> BoxAdapter:
    return BoxAdapter(
        access_token="box_at",
        config=get_provider_config("box"),
        http_client=client,
    )


def _c(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_list_root_uses_folder_zero() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/2.0/folders/0/items"
        return httpx.Response(
            200,
            json={
                "entries": [
                    {
                        "id": "11111",
                        "type": "folder",
                        "name": "Reports",
                    },
                    {
                        "id": "22222",
                        "type": "file",
                        "name": "q1.pdf",
                        "size": 8192,
                        "modified_at": "2026-01-10T10:00:00Z",
                    },
                ]
            },
        )

    async with _c(handler) as c:
        entries = await _adapter(c).list_resources()
    assert len(entries) == 2
    assert entries[1].size_bytes == 8192


@pytest.mark.asyncio
async def test_list_subfolder() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/2.0/folders/123/items"
        return httpx.Response(200, json={"entries": []})

    async with _c(handler) as c:
        await _adapter(c).list_resources("123")


@pytest.mark.asyncio
async def test_read_returns_inline_text() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/content"):
            return httpx.Response(
                200,
                content=b"box hello",
                headers={"Content-Type": "text/plain"},
            )
        return httpx.Response(
            200,
            json={
                "id": "FID",
                "type": "file",
                "name": "note.txt",
                "size": 9,
            },
        )

    async with _c(handler) as c:
        result = await _adapter(c).read_resource("FID")
    assert result.text == "box hello"


@pytest.mark.asyncio
async def test_write_uses_upload_host_with_multipart() -> None:
    seen: dict[str, Any] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["url"] = str(req.url)
        seen["content_type"] = req.headers["Content-Type"]
        seen["body"] = req.content
        return httpx.Response(
            200,
            json={
                "entries": [
                    {
                        "id": "NEW",
                        "type": "file",
                        "name": "out.txt",
                        "size": 5,
                    }
                ]
            },
        )

    async with _c(handler) as c:
        created = await _adapter(c).write_resource(
            parent_id="0", name="out.txt", content=b"hello"
        )
    assert created.id == "NEW"
    assert "upload.box.com/api/2.0/files/content" in seen["url"]
    assert seen["content_type"].startswith("multipart/form-data")
    body = seen["body"].decode("utf-8", errors="replace")
    assert "attributes" in body
    assert '"name": "out.txt"' in body
    assert "hello" in body


@pytest.mark.asyncio
async def test_search_passes_query() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/2.0/search"
        assert req.url.params["query"] == "report"
        return httpx.Response(200, json={"entries": []})

    async with _c(handler) as c:
        await _adapter(c).search("report")


@pytest.mark.asyncio
async def test_get_usage() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "USER123",
                "space_used": 12345,
                "space_amount": 100_000_000,
            },
        )

    async with _c(handler) as c:
        usage = await _adapter(c).get_usage()
    assert usage.used_bytes == 12345
    assert usage.total_bytes == 100_000_000


@pytest.mark.asyncio
async def test_fetch_account_info() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "USER123",
                "login": "alice@example.com",
                "name": "Alice",
            },
        )

    async with _c(handler) as c:
        sub, label = await BoxAdapter.fetch_account_info(
            access_token="x", http_client=c
        )
    assert sub == "USER123"
    assert label == "alice@example.com"


@pytest.mark.asyncio
async def test_401_unavailable() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401, json={"error_summary": "invalid_token"}
        )

    async with _c(handler) as c:
        with pytest.raises(IntegrationUnavailable):
            await _adapter(c).list_resources()
