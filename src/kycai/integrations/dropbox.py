"""Dropbox adapter.

Dropbox API v2 quirks:

* Endpoint paths are ``/2/<namespace>/<verb>``, body is JSON, even for
  what feels like a GET (list_folder, download metadata).
* Downloads / uploads carry params via the ``Dropbox-API-Arg`` header,
  not the JSON body.  Body is the raw file content.
* File identifiers are *paths* (``/path/to/file``).  The ``id:abc...``
  cursor is also returned by ``list_folder`` and is the stable id we
  put in ``CloudFile.id``.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

import httpx

from kycai.integrations._http_util import (
    AuthedJSONClient,
    DEFAULT_TIMEOUT,
    INLINE_TEXT_MAX_BYTES,
    maybe_text,
    raise_on_error,
)
from kycai.integrations.provider_base import (
    CloudFile,
    CloudReadResult,
    CloudUsage,
    IntegrationError,
    IntegrationUnavailable,
    ProviderKind,
    register_provider,
)
from kycai.integrations.provider_configs import ProviderConfig


_API = "https://api.dropboxapi.com/2"
_CONTENT_API = "https://content.dropboxapi.com/2"
_PROVIDER_DISPLAY = "Dropbox"


@register_provider
class DropboxAdapter:
    provider: str = "dropbox"
    kind: ProviderKind = "storage"
    scopes: tuple[str, ...] = (
        "files.content.read",
        "files.content.write",
        "files.metadata.read",
        "account_info.read",
    )

    def __init__(
        self,
        *,
        access_token: str,
        config: ProviderConfig,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._config = config
        self._http = http_client
        self._client = AuthedJSONClient(
            access_token=access_token,
            provider_display=_PROVIDER_DISPLAY,
            http_client=http_client,
        )
        self._access_token = access_token

    # ------------------ CloudIntegration ----------------------------------

    async def list_resources(
        self, parent_id: str | None = None, *, limit: int = 100
    ) -> list[CloudFile]:
        path = "" if (parent_id in (None, "", "root")) else parent_id
        if path and not path.startswith("/"):
            path = "/" + path
        body = {
            "path": path,
            "recursive": False,
            "limit": max(1, min(limit, 2000)),
            "include_deleted": False,
        }
        resp = await self._client.post(
            f"{_API}/files/list_folder",
            json=body,
            headers={"Content-Type": "application/json"},
        )
        data = resp.json()
        return [_to_cloud_file(e) for e in data.get("entries", [])]

    async def read_resource(self, resource_id: str) -> CloudReadResult:
        # First a metadata call so we know mime + size.
        meta = await self._client.post(
            f"{_API}/files/get_metadata",
            json={"path": resource_id},
            headers={"Content-Type": "application/json"},
        )
        cloud_file = _to_cloud_file(meta.json())

        # Dropbox doesn't return MIME types; we'll sniff from extension.
        sniffed = _sniff_mime(cloud_file.name)
        size = cloud_file.size_bytes or 0
        if size > INLINE_TEXT_MAX_BYTES:
            return CloudReadResult(
                file=cloud_file, text=None, binary_url=cloud_file.web_url
            )
        client = self._http or httpx.AsyncClient(timeout=DEFAULT_TIMEOUT)
        close_after = self._http is None
        try:
            resp = await client.post(
                f"{_CONTENT_API}/files/download",
                headers={
                    "Authorization": f"Bearer {self._access_token}",
                    "Dropbox-API-Arg": json.dumps({"path": resource_id}),
                },
            )
        finally:
            if close_after:
                await client.aclose()
        raise_on_error(resp, provider_display=_PROVIDER_DISPLAY)
        text = maybe_text(resp.content, sniffed)
        return CloudReadResult(
            file=cloud_file,
            text=text,
            binary_url=cloud_file.web_url if text is None else None,
        )

    async def write_resource(
        self,
        *,
        parent_id: str,
        name: str,
        content: bytes,
        mime_type: str | None = None,
    ) -> CloudFile:
        path = parent_id.rstrip("/") if parent_id and parent_id != "root" else ""
        if path and not path.startswith("/"):
            path = "/" + path
        full = f"{path}/{name}" if path else f"/{name}"
        arg = {
            "path": full,
            "mode": "add",
            "autorename": True,
            "mute": False,
            "strict_conflict": False,
        }
        client = self._http or httpx.AsyncClient(timeout=DEFAULT_TIMEOUT)
        close_after = self._http is None
        try:
            resp = await client.post(
                f"{_CONTENT_API}/files/upload",
                headers={
                    "Authorization": f"Bearer {self._access_token}",
                    "Content-Type": "application/octet-stream",
                    "Dropbox-API-Arg": json.dumps(arg),
                },
                content=content,
            )
        finally:
            if close_after:
                await client.aclose()
        raise_on_error(resp, provider_display=_PROVIDER_DISPLAY)
        return _to_cloud_file(resp.json())

    async def search(
        self, query: str, *, limit: int = 20
    ) -> list[CloudFile]:
        body = {
            "query": query,
            "options": {
                "max_results": max(1, min(limit, 1000)),
                "file_status": "active",
            },
        }
        resp = await self._client.post(
            f"{_API}/files/search_v2",
            json=body,
            headers={"Content-Type": "application/json"},
        )
        data = resp.json()
        out: list[CloudFile] = []
        for match in data.get("matches", []):
            meta = match.get("metadata", {}).get("metadata", {})
            if meta:
                out.append(_to_cloud_file(meta))
        return out

    async def get_usage(self) -> CloudUsage:
        try:
            data = await self._client.post_json(
                f"{_API}/users/get_space_usage",
                json=None,
                headers={"Content-Type": "application/json"},
            )
        except IntegrationError:
            return CloudUsage()
        used = int(data.get("used", 0))
        allocation = data.get("allocation", {}) or {}
        total = allocation.get("allocated")
        return CloudUsage(
            used_bytes=used,
            total_bytes=int(total) if total is not None else None,
        )

    # ------------------ provider extras -----------------------------------

    @classmethod
    async def fetch_account_info(
        cls,
        *,
        access_token: str,
        http_client: httpx.AsyncClient | None = None,
    ) -> tuple[str, str | None]:
        client = http_client or httpx.AsyncClient(timeout=DEFAULT_TIMEOUT)
        close_after = http_client is None
        try:
            resp = await client.post(
                f"{_API}/users/get_current_account",
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": "application/json",
                },
            )
        finally:
            if close_after:
                await client.aclose()
        raise_on_error(resp, provider_display=_PROVIDER_DISPLAY)
        data = resp.json()
        return str(data.get("account_id", "")), (
            data.get("email")
            or (data.get("name", {}).get("display_name") if isinstance(data.get("name"), dict) else None)
        )


# ----------------------------- helpers -------------------------------------


def _to_cloud_file(e: dict[str, Any]) -> CloudFile:
    tag = e.get(".tag", "")
    is_folder = tag == "folder"
    size = e.get("size")
    modified: datetime | None = None
    raw = e.get("server_modified") or e.get("client_modified")
    if raw:
        try:
            modified = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except (ValueError, AttributeError):
            modified = None
    path = e.get("path_display") or e.get("path_lower")
    return CloudFile(
        id=e.get("id") or path or e.get("name", ""),
        name=e.get("name", ""),
        path=path,
        size_bytes=int(size) if isinstance(size, (int, float)) else None,
        mime_type=None,
        is_folder=is_folder,
        modified_at=modified,
        web_url=None,
    )


def _sniff_mime(name: str) -> str:
    lower = name.lower()
    if lower.endswith(".txt"):
        return "text/plain"
    if lower.endswith(".md"):
        return "text/markdown"
    if lower.endswith(".json"):
        return "application/json"
    if lower.endswith(".csv"):
        return "text/csv"
    if lower.endswith(".html") or lower.endswith(".htm"):
        return "text/html"
    return "application/octet-stream"
