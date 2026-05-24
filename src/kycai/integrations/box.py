"""Box adapter via Box API v2.

API base: ``https://api.box.com/2.0`` for metadata; uploads use a
separate host (``https://upload.box.com/api/2.0``).

Notable bits:

* Root folder id is ``"0"`` (string).  Box doesn't accept ``"root"``.
* Uploads are multipart/form-data, with the metadata JSON in an
  ``attributes`` form field and the binary in a ``file`` field.
* Search: ``/2.0/search?query=...&limit=...&content_types=name,file_content``.
* Quota: ``/2.0/users/me`` returns ``space_amount`` (total) +
  ``space_used``.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any
from urllib.parse import quote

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
    ProviderKind,
    register_provider,
)
from kycai.integrations.provider_configs import ProviderConfig


_API = "https://api.box.com/2.0"
_UPLOAD_API = "https://upload.box.com/api/2.0"
_PROVIDER_DISPLAY = "Box"


@register_provider
class BoxAdapter:
    provider: str = "box"
    kind: ProviderKind = "storage"
    scopes: tuple[str, ...] = ("root_readwrite",)

    def __init__(
        self,
        *,
        access_token: str,
        config: ProviderConfig,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._config = config
        self._http = http_client
        self._access_token = access_token
        self._client = AuthedJSONClient(
            access_token=access_token,
            provider_display=_PROVIDER_DISPLAY,
            http_client=http_client,
        )

    # ------------------ CloudIntegration ----------------------------------

    async def list_resources(
        self, parent_id: str | None = None, *, limit: int = 100
    ) -> list[CloudFile]:
        fid = parent_id or "0"
        if fid == "root":
            fid = "0"
        params = {
            "limit": str(max(1, min(limit, 1000))),
            "fields": "id,name,size,modified_at,type,parent",
        }
        data = await self._client.get_json(
            f"{_API}/folders/{quote(fid)}/items", params=params
        )
        return [_to_cloud_file(e) for e in data.get("entries", [])]

    async def read_resource(self, resource_id: str) -> CloudReadResult:
        meta = await self._client.get_json(
            f"{_API}/files/{quote(resource_id)}",
            params={
                "fields": (
                    "id,name,size,modified_at,extension,type,parent"
                )
            },
        )
        cloud_file = _to_cloud_file(meta)
        size = cloud_file.size_bytes or 0
        if size > INLINE_TEXT_MAX_BYTES:
            return CloudReadResult(
                file=cloud_file, text=None, binary_url=cloud_file.web_url
            )
        client = self._http or httpx.AsyncClient(timeout=DEFAULT_TIMEOUT)
        close_after = self._http is None
        try:
            resp = await client.get(
                f"{_API}/files/{quote(resource_id)}/content",
                headers={"Authorization": f"Bearer {self._access_token}"},
                follow_redirects=True,
            )
        finally:
            if close_after:
                await client.aclose()
        raise_on_error(resp, provider_display=_PROVIDER_DISPLAY)
        mime = _sniff_mime(cloud_file.name)
        text = maybe_text(resp.content, mime)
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
        pid = parent_id or "0"
        if pid == "root":
            pid = "0"
        attributes = json.dumps({"name": name, "parent": {"id": pid}})
        files = {
            "attributes": (None, attributes, "application/json"),
            "file": (
                name,
                content,
                mime_type or _sniff_mime(name),
            ),
        }
        client = self._http or httpx.AsyncClient(timeout=DEFAULT_TIMEOUT)
        close_after = self._http is None
        try:
            resp = await client.post(
                f"{_UPLOAD_API}/files/content",
                headers={"Authorization": f"Bearer {self._access_token}"},
                files=files,  # type: ignore[arg-type]
            )
        finally:
            if close_after:
                await client.aclose()
        raise_on_error(resp, provider_display=_PROVIDER_DISPLAY)
        data = resp.json()
        entries = data.get("entries") or [data]
        return _to_cloud_file(entries[0])

    async def search(
        self, query: str, *, limit: int = 20
    ) -> list[CloudFile]:
        params = {
            "query": query,
            "limit": str(max(1, min(limit, 200))),
            "content_types": "name,file_content",
        }
        data = await self._client.get_json(
            f"{_API}/search", params=params
        )
        return [_to_cloud_file(e) for e in data.get("entries", [])]

    async def get_usage(self) -> CloudUsage:
        try:
            data = await self._client.get_json(f"{_API}/users/me")
        except IntegrationError:
            return CloudUsage()
        return CloudUsage(
            used_bytes=int(data.get("space_used", 0)) if data.get("space_used") is not None else None,
            total_bytes=int(data.get("space_amount")) if data.get("space_amount") else None,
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
            resp = await client.get(
                f"{_API}/users/me",
                headers={"Authorization": f"Bearer {access_token}"},
            )
        finally:
            if close_after:
                await client.aclose()
        raise_on_error(resp, provider_display=_PROVIDER_DISPLAY)
        data = resp.json()
        return str(data.get("id", "")), (
            data.get("login") or data.get("name")
        )


# ----------------------------- helpers -------------------------------------


def _to_cloud_file(e: dict[str, Any]) -> CloudFile:
    typ = e.get("type", "")
    is_folder = typ == "folder"
    size = e.get("size")
    modified: datetime | None = None
    raw = e.get("modified_at")
    if raw:
        try:
            modified = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            modified = None
    return CloudFile(
        id=str(e.get("id", "")),
        name=e.get("name", ""),
        path=None,
        size_bytes=int(size) if isinstance(size, (int, float)) else None,
        mime_type=None,
        is_folder=is_folder,
        modified_at=modified,
        web_url=None,
    )


def _sniff_mime(name: str) -> str:
    lower = (name or "").lower()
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
    if lower.endswith(".pdf"):
        return "application/pdf"
    return "application/octet-stream"
