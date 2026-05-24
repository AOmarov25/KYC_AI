"""OneDrive adapter via Microsoft Graph API.

Graph base: ``https://graph.microsoft.com/v1.0``.  Personal /
work-school accounts share the v1.0 surface for the file-system
endpoints we use here.

Notable bits:

* Folder children: ``/me/drive/items/{id}/children`` (or
  ``/me/drive/root/children`` for root).
* Content download: ``/me/drive/items/{id}/content`` returns a 302 to
  a one-shot URL; httpx follows redirects by default.
* Search: ``/me/drive/root/search(q='X')`` — Graph wraps the query in
  parentheses, so we URL-encode the q parameter.
* Upload (≤4MB simple PUT): ``/me/drive/items/{parent}:/{name}:/content``.
"""

from __future__ import annotations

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


_API = "https://graph.microsoft.com/v1.0"
_PROVIDER_DISPLAY = "OneDrive"


@register_provider
class OneDriveAdapter:
    provider: str = "onedrive"
    kind: ProviderKind = "storage"
    scopes: tuple[str, ...] = ("Files.ReadWrite", "offline_access", "User.Read")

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
        if parent_id in (None, "", "root"):
            url = f"{_API}/me/drive/root/children"
        else:
            url = f"{_API}/me/drive/items/{quote(parent_id)}/children"
        params = {"$top": str(max(1, min(limit, 999)))}
        data = await self._client.get_json(url, params=params)
        return [_to_cloud_file(e) for e in data.get("value", [])]

    async def read_resource(self, resource_id: str) -> CloudReadResult:
        meta = await self._client.get_json(
            f"{_API}/me/drive/items/{quote(resource_id)}"
        )
        cloud_file = _to_cloud_file(meta)
        mime = cloud_file.mime_type or _sniff_mime(cloud_file.name)
        size = cloud_file.size_bytes or 0
        if size > INLINE_TEXT_MAX_BYTES:
            return CloudReadResult(
                file=cloud_file, text=None, binary_url=cloud_file.web_url
            )
        client = self._http or httpx.AsyncClient(timeout=DEFAULT_TIMEOUT)
        close_after = self._http is None
        try:
            resp = await client.get(
                f"{_API}/me/drive/items/{quote(resource_id)}/content",
                headers={"Authorization": f"Bearer {self._access_token}"},
                follow_redirects=True,
            )
        finally:
            if close_after:
                await client.aclose()
        raise_on_error(resp, provider_display=_PROVIDER_DISPLAY)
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
        mime = mime_type or _sniff_mime(name)
        if parent_id in ("", "root"):
            url = f"{_API}/me/drive/root:/{quote(name)}:/content"
        else:
            url = (
                f"{_API}/me/drive/items/{quote(parent_id)}:/{quote(name)}:/content"
            )
        client = self._http or httpx.AsyncClient(timeout=DEFAULT_TIMEOUT)
        close_after = self._http is None
        try:
            resp = await client.put(
                url,
                headers={
                    "Authorization": f"Bearer {self._access_token}",
                    "Content-Type": mime,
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
        safe = query.replace("'", "''")
        url = f"{_API}/me/drive/root/search(q='{quote(safe)}')"
        params = {"$top": str(max(1, min(limit, 200)))}
        data = await self._client.get_json(url, params=params)
        return [_to_cloud_file(e) for e in data.get("value", [])]

    async def get_usage(self) -> CloudUsage:
        try:
            data = await self._client.get_json(f"{_API}/me/drive")
        except IntegrationError:
            return CloudUsage()
        quota = data.get("quota", {}) or {}
        return CloudUsage(
            used_bytes=int(quota.get("used", 0)) if quota.get("used") is not None else None,
            total_bytes=int(quota.get("total")) if quota.get("total") else None,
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
                f"{_API}/me",
                headers={"Authorization": f"Bearer {access_token}"},
            )
        finally:
            if close_after:
                await client.aclose()
        raise_on_error(resp, provider_display=_PROVIDER_DISPLAY)
        data = resp.json()
        return str(data.get("id", "")), (
            data.get("userPrincipalName")
            or data.get("mail")
            or data.get("displayName")
        )


# ----------------------------- helpers -------------------------------------


def _to_cloud_file(e: dict[str, Any]) -> CloudFile:
    is_folder = "folder" in e
    file_meta = e.get("file") or {}
    size = e.get("size")
    modified: datetime | None = None
    raw = e.get("lastModifiedDateTime") or e.get("modifiedDateTime")
    if raw:
        try:
            modified = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            modified = None
    return CloudFile(
        id=e.get("id", ""),
        name=e.get("name", ""),
        path=e.get("parentReference", {}).get("path"),
        size_bytes=int(size) if isinstance(size, (int, float)) else None,
        mime_type=file_meta.get("mimeType"),
        is_folder=is_folder,
        modified_at=modified,
        web_url=e.get("webUrl"),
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
