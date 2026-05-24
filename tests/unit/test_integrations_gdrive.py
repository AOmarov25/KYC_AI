"""Tests for ``kycai.integrations.gdrive.GoogleDriveAdapter``.

All HTTP is faked through ``httpx.MockTransport`` — zero network.
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from kycai.integrations.gdrive import GoogleDriveAdapter
from kycai.integrations.provider_base import (
    IntegrationError,
    IntegrationUnavailable,
)
from kycai.integrations.provider_configs import get_provider_config


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _adapter(client: httpx.AsyncClient) -> GoogleDriveAdapter:
    return GoogleDriveAdapter(
        access_token="fake_at",
        config=get_provider_config("gdrive"),
        http_client=client,
    )


# ----------------------------- list ----------------------------------------


@pytest.mark.asyncio
async def test_list_resources_root() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/drive/v3/files"
        q = dict(req.url.params)
        assert "'root' in parents" in q["q"]
        return httpx.Response(
            200,
            json={
                "files": [
                    {
                        "id": "fid1",
                        "name": "doc.txt",
                        "mimeType": "text/plain",
                        "size": "42",
                        "modifiedTime": "2026-01-15T10:30:00.000Z",
                        "webViewLink": "https://drive.google.com/file/d/fid1",
                    },
                    {
                        "id": "fid2",
                        "name": "Folder",
                        "mimeType": "application/vnd.google-apps.folder",
                    },
                ]
            },
        )

    async with _client(handler) as c:
        entries = await _adapter(c).list_resources()
    assert len(entries) == 2
    assert entries[0].id == "fid1"
    assert entries[0].size_bytes == 42
    assert entries[0].is_folder is False
    assert entries[1].is_folder is True


@pytest.mark.asyncio
async def test_list_resources_subfolder() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert "'sub-folder-id' in parents" in req.url.params["q"]
        return httpx.Response(200, json={"files": []})

    async with _client(handler) as c:
        entries = await _adapter(c).list_resources("sub-folder-id")
    assert entries == []


@pytest.mark.asyncio
async def test_list_resources_uses_authorization_header() -> None:
    captured: dict[str, str] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        captured["auth"] = req.headers["Authorization"]
        return httpx.Response(200, json={"files": []})

    async with _client(handler) as c:
        await _adapter(c).list_resources()
    assert captured["auth"] == "Bearer fake_at"


# ----------------------------- read ----------------------------------------


@pytest.mark.asyncio
async def test_read_plain_text_returns_inline_text() -> None:
    calls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req.url.path)
        if req.url.path.endswith("/fid1"):
            if "alt" in req.url.params:
                return httpx.Response(
                    200,
                    headers={"Content-Type": "text/plain"},
                    content=b"hello drive",
                )
            return httpx.Response(
                200,
                json={
                    "id": "fid1",
                    "name": "doc.txt",
                    "mimeType": "text/plain",
                    "size": "11",
                    "webViewLink": "https://drive.google.com/d/fid1",
                },
            )
        return httpx.Response(404)

    async with _client(handler) as c:
        result = await _adapter(c).read_resource("fid1")
    assert result.text == "hello drive"
    assert result.binary_url is None


@pytest.mark.asyncio
async def test_read_google_doc_uses_export() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/export"):
            assert req.url.params["mimeType"] == "text/plain"
            return httpx.Response(
                200,
                headers={"Content-Type": "text/plain"},
                content=b"exported content",
            )
        return httpx.Response(
            200,
            json={
                "id": "doc1",
                "name": "MyDoc",
                "mimeType": "application/vnd.google-apps.document",
                "webViewLink": "https://docs.google.com/d/doc1",
            },
        )

    async with _client(handler) as c:
        result = await _adapter(c).read_resource("doc1")
    assert result.text == "exported content"


@pytest.mark.asyncio
async def test_read_binary_returns_url() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if "alt" in req.url.params:
            return httpx.Response(
                200,
                headers={"Content-Type": "application/octet-stream"},
                content=b"\x00\x01\x02\x03",
            )
        return httpx.Response(
            200,
            json={
                "id": "bin1",
                "name": "file.bin",
                "mimeType": "application/octet-stream",
                "size": "4",
                "webViewLink": "https://drive.google.com/file/d/bin1",
            },
        )

    async with _client(handler) as c:
        result = await _adapter(c).read_resource("bin1")
    assert result.text is None
    assert result.binary_url == "https://drive.google.com/file/d/bin1"


@pytest.mark.asyncio
async def test_read_large_file_skips_download() -> None:
    huge = 20 * 1024 * 1024  # 20MB

    def handler(req: httpx.Request) -> httpx.Response:
        if "alt" in req.url.params:
            pytest.fail("must not download a >10MB binary inline")
        return httpx.Response(
            200,
            json={
                "id": "big1",
                "name": "video.mp4",
                "mimeType": "video/mp4",
                "size": str(huge),
                "webViewLink": "https://drive.google.com/file/d/big1",
            },
        )

    async with _client(handler) as c:
        result = await _adapter(c).read_resource("big1")
    assert result.text is None
    assert result.binary_url == "https://drive.google.com/file/d/big1"


# ----------------------------- search --------------------------------------


@pytest.mark.asyncio
async def test_search_query_is_quoted() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        q = req.url.params["q"]
        assert "fullText contains" in q
        assert "trashed = false" in q
        return httpx.Response(200, json={"files": []})

    async with _client(handler) as c:
        await _adapter(c).search("hello")


@pytest.mark.asyncio
async def test_search_escapes_quotes() -> None:
    seen: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req.url.params["q"])
        return httpx.Response(200, json={"files": []})

    async with _client(handler) as c:
        await _adapter(c).search("o'reilly")
    # Single-quote in the query must be escaped or no longer terminating.
    q = seen[0]
    # The escape sequence wins — the substring "fullText contains 'o\\'reilly'"
    # appears as our quoted predicate.
    assert "o\\'reilly" in q


# ----------------------------- write ---------------------------------------


@pytest.mark.asyncio
async def test_write_resource_multipart_payload() -> None:
    seen: dict[str, Any] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["url"] = str(req.url)
        seen["content_type"] = req.headers["Content-Type"]
        seen["body"] = req.content
        return httpx.Response(
            200,
            json={
                "id": "new1",
                "name": "out.txt",
                "mimeType": "text/plain",
                "webViewLink": "https://drive.google.com/file/d/new1",
            },
        )

    async with _client(handler) as c:
        created = await _adapter(c).write_resource(
            parent_id="folder1",
            name="out.txt",
            content=b"hello",
            mime_type="text/plain",
        )
    assert created.id == "new1"
    assert "upload/drive/v3/files" in seen["url"]
    assert "uploadType=multipart" in seen["url"]
    assert seen["content_type"].startswith("multipart/related; boundary=")
    body = seen["body"].decode("utf-8", errors="replace")
    # Metadata + content both present
    assert '"name": "out.txt"' in body
    assert '"parents": ["folder1"]' in body
    assert "hello" in body


@pytest.mark.asyncio
async def test_write_resource_root_parent_omits_parents_array() -> None:
    seen: dict[str, Any] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["body"] = req.content.decode("utf-8", errors="replace")
        return httpx.Response(200, json={"id": "x", "name": "x"})

    async with _client(handler) as c:
        await _adapter(c).write_resource(
            parent_id="root", name="x.txt", content=b"y"
        )
    # root parent → empty parents array
    assert '"parents": []' in seen["body"]


# ----------------------------- usage ---------------------------------------


@pytest.mark.asyncio
async def test_get_usage() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path.endswith("/about")
        return httpx.Response(
            200,
            json={
                "storageQuota": {
                    "usage": "12345",
                    "limit": "100000000",
                }
            },
        )

    async with _client(handler) as c:
        usage = await _adapter(c).get_usage()
    assert usage.used_bytes == 12345
    assert usage.total_bytes == 100_000_000


@pytest.mark.asyncio
async def test_get_usage_unlimited_quota() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"storageQuota": {"usage": "10", "limit": None}},
        )

    async with _client(handler) as c:
        usage = await _adapter(c).get_usage()
    assert usage.used_bytes == 10
    assert usage.total_bytes is None


# ----------------------------- errors --------------------------------------


@pytest.mark.asyncio
async def test_401_raises_integration_unavailable() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            json={"error": {"message": "Invalid Credentials"}},
        )

    async with _client(handler) as c:
        with pytest.raises(IntegrationUnavailable):
            await _adapter(c).list_resources()


@pytest.mark.asyncio
async def test_403_raises_integration_unavailable() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            403, json={"error": {"message": "Insufficient scope"}}
        )

    async with _client(handler) as c:
        with pytest.raises(IntegrationUnavailable):
            await _adapter(c).list_resources()


@pytest.mark.asyncio
async def test_5xx_raises_integration_error() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="oops")

    async with _client(handler) as c:
        with pytest.raises(IntegrationError):
            await _adapter(c).list_resources()


# ----------------------------- fetch_account_info --------------------------


@pytest.mark.asyncio
async def test_fetch_account_info() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.host == "www.googleapis.com"
        assert req.headers["Authorization"] == "Bearer some_at"
        return httpx.Response(
            200,
            json={
                "sub": "1098765432",
                "email": "alice@example.com",
            },
        )

    async with _client(handler) as c:
        sub, email = await GoogleDriveAdapter.fetch_account_info(
            access_token="some_at", http_client=c
        )
    assert sub == "1098765432"
    assert email == "alice@example.com"


# ----------------------------- registration --------------------------------


def test_adapter_registered() -> None:
    from kycai.integrations.provider_base import get_provider_class
    cls = get_provider_class("gdrive")
    assert cls is GoogleDriveAdapter
