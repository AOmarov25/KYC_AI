"""Tests for ``kycai.integrations.dropbox.DropboxAdapter``."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from kycai.integrations.dropbox import DropboxAdapter
from kycai.integrations.provider_base import (
    IntegrationError,
    IntegrationUnavailable,
)
from kycai.integrations.provider_configs import get_provider_config


def _adapter(client: httpx.AsyncClient) -> DropboxAdapter:
    return DropboxAdapter(
        access_token="dbx_at",
        config=get_provider_config("dropbox"),
        http_client=client,
    )


def _c(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_list_root_uses_empty_path() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode())
        assert body["path"] == ""
        return httpx.Response(
            200,
            json={
                "entries": [
                    {
                        ".tag": "folder",
                        "id": "id:abc",
                        "name": "docs",
                        "path_display": "/docs",
                    },
                    {
                        ".tag": "file",
                        "id": "id:def",
                        "name": "hello.txt",
                        "path_display": "/hello.txt",
                        "size": 12,
                        "server_modified": "2026-01-01T10:00:00Z",
                    },
                ]
            },
        )

    async with _c(handler) as c:
        entries = await _adapter(c).list_resources()
    assert len(entries) == 2
    assert entries[0].is_folder is True
    assert entries[1].size_bytes == 12


@pytest.mark.asyncio
async def test_list_subfolder_path() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode())
        assert body["path"] == "/work"
        return httpx.Response(200, json={"entries": []})

    async with _c(handler) as c:
        await _adapter(c).list_resources("work")


@pytest.mark.asyncio
async def test_read_uses_dropbox_api_arg_header() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if "get_metadata" in req.url.path:
            return httpx.Response(
                200,
                json={
                    ".tag": "file",
                    "id": "id:xyz",
                    "name": "note.txt",
                    "path_display": "/note.txt",
                    "size": 6,
                },
            )
        # download
        assert "files/download" in req.url.path
        arg = json.loads(req.headers["Dropbox-API-Arg"])
        assert arg["path"] == "id:xyz"
        return httpx.Response(
            200, content=b"hello!", headers={"Content-Type": "text/plain"}
        )

    async with _c(handler) as c:
        result = await _adapter(c).read_resource("id:xyz")
    assert result.text == "hello!"


@pytest.mark.asyncio
async def test_write_uploads_to_content_api() -> None:
    seen: dict[str, Any] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["url"] = str(req.url)
        seen["arg"] = json.loads(req.headers["Dropbox-API-Arg"])
        seen["body"] = req.content
        return httpx.Response(
            200,
            json={
                ".tag": "file",
                "id": "id:new",
                "name": "out.txt",
                "path_display": "/folder/out.txt",
                "size": 5,
            },
        )

    async with _c(handler) as c:
        created = await _adapter(c).write_resource(
            parent_id="/folder", name="out.txt", content=b"hello"
        )
    assert created.name == "out.txt"
    assert "files/upload" in seen["url"]
    assert seen["arg"]["path"] == "/folder/out.txt"
    assert seen["body"] == b"hello"


@pytest.mark.asyncio
async def test_search_returns_files() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode())
        assert body["query"] == "tax"
        return httpx.Response(
            200,
            json={
                "matches": [
                    {
                        "metadata": {
                            "metadata": {
                                ".tag": "file",
                                "id": "id:tax",
                                "name": "tax-2025.pdf",
                                "path_display": "/tax-2025.pdf",
                                "size": 1024,
                            }
                        }
                    }
                ]
            },
        )

    async with _c(handler) as c:
        hits = await _adapter(c).search("tax")
    assert len(hits) == 1
    assert hits[0].name == "tax-2025.pdf"


@pytest.mark.asyncio
async def test_get_usage() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path.endswith("/users/get_space_usage")
        return httpx.Response(
            200,
            json={
                "used": 12345,
                "allocation": {"allocated": 2_000_000_000},
            },
        )

    async with _c(handler) as c:
        usage = await _adapter(c).get_usage()
    assert usage.used_bytes == 12345
    assert usage.total_bytes == 2_000_000_000


@pytest.mark.asyncio
async def test_fetch_account_info() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert "users/get_current_account" in req.url.path
        return httpx.Response(
            200,
            json={
                "account_id": "dbid:AABBCC",
                "email": "user@example.com",
                "name": {"display_name": "Alice"},
            },
        )

    async with _c(handler) as c:
        acc, label = await DropboxAdapter.fetch_account_info(
            access_token="x", http_client=c
        )
    assert acc == "dbid:AABBCC"
    assert label == "user@example.com"


@pytest.mark.asyncio
async def test_401_maps_to_integration_unavailable() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401, json={"error_summary": "invalid_access_token/"}
        )

    async with _c(handler) as c:
        with pytest.raises(IntegrationUnavailable):
            await _adapter(c).list_resources()
