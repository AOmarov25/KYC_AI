"""Tests for ``kycai.integrations.onedrive.OneDriveAdapter``."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from kycai.integrations.onedrive import OneDriveAdapter
from kycai.integrations.provider_base import IntegrationUnavailable
from kycai.integrations.provider_configs import get_provider_config


def _adapter(client: httpx.AsyncClient) -> OneDriveAdapter:
    return OneDriveAdapter(
        access_token="msgraph_at",
        config=get_provider_config("onedrive"),
        http_client=client,
    )


def _c(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_list_root_hits_root_children() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/v1.0/me/drive/root/children"
        return httpx.Response(
            200,
            json={
                "value": [
                    {
                        "id": "ITEM1",
                        "name": "doc.docx",
                        "size": 4096,
                        "file": {
                            "mimeType": (
                                "application/vnd.openxmlformats-"
                                "officedocument.wordprocessingml.document"
                            )
                        },
                        "lastModifiedDateTime": "2026-02-01T09:00:00Z",
                        "webUrl": "https://onedrive.live.com/edit?ITEM1",
                    },
                    {
                        "id": "FOLDER1",
                        "name": "Photos",
                        "folder": {"childCount": 12},
                    },
                ]
            },
        )

    async with _c(handler) as c:
        entries = await _adapter(c).list_resources()
    assert len(entries) == 2
    assert entries[0].size_bytes == 4096
    assert entries[1].is_folder is True


@pytest.mark.asyncio
async def test_list_subfolder() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/v1.0/me/drive/items/SUB/children"
        return httpx.Response(200, json={"value": []})

    async with _c(handler) as c:
        await _adapter(c).list_resources("SUB")


@pytest.mark.asyncio
async def test_read_returns_inline_text() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/content"):
            return httpx.Response(
                200,
                content=b"hello onedrive",
                headers={"Content-Type": "text/plain"},
            )
        return httpx.Response(
            200,
            json={
                "id": "FID",
                "name": "note.txt",
                "size": 14,
                "file": {"mimeType": "text/plain"},
                "webUrl": "https://onedrive.live.com/FID",
            },
        )

    async with _c(handler) as c:
        result = await _adapter(c).read_resource("FID")
    assert result.text == "hello onedrive"


@pytest.mark.asyncio
async def test_write_uses_put_to_content_endpoint() -> None:
    seen: dict[str, Any] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["url"] = str(req.url)
        seen["method"] = req.method
        seen["body"] = req.content
        return httpx.Response(
            200,
            json={
                "id": "NEW",
                "name": "out.txt",
                "size": 5,
                "file": {"mimeType": "text/plain"},
                "webUrl": "https://onedrive.live.com/NEW",
            },
        )

    async with _c(handler) as c:
        await _adapter(c).write_resource(
            parent_id="root", name="out.txt", content=b"hello"
        )
    assert seen["method"] == "PUT"
    assert "/me/drive/root:/out.txt:/content" in seen["url"]
    assert seen["body"] == b"hello"


@pytest.mark.asyncio
async def test_search_url() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert "/me/drive/root/search" in req.url.path
        assert "tax" in req.url.path
        return httpx.Response(200, json={"value": []})

    async with _c(handler) as c:
        await _adapter(c).search("tax")


@pytest.mark.asyncio
async def test_get_usage() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/v1.0/me/drive"
        return httpx.Response(
            200,
            json={
                "quota": {
                    "used": 123456789,
                    "total": 5_368_709_120,
                }
            },
        )

    async with _c(handler) as c:
        usage = await _adapter(c).get_usage()
    assert usage.used_bytes == 123_456_789
    assert usage.total_bytes == 5_368_709_120


@pytest.mark.asyncio
async def test_fetch_account_info_userprincipalname_preferred() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "AAD-123",
                "userPrincipalName": "alice@contoso.onmicrosoft.com",
                "displayName": "Alice",
            },
        )

    async with _c(handler) as c:
        sub, label = await OneDriveAdapter.fetch_account_info(
            access_token="x", http_client=c
        )
    assert sub == "AAD-123"
    assert label == "alice@contoso.onmicrosoft.com"


@pytest.mark.asyncio
async def test_401_unavailable() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401, json={"error": {"message": "Access token rejected"}}
        )

    async with _c(handler) as c:
        with pytest.raises(IntegrationUnavailable):
            await _adapter(c).list_resources()
