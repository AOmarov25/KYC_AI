"""Google Drive adapter — first concrete ``CloudIntegration``
implementation (Phase I3 pathfinder).

Talks to Drive API v3:
    https://developers.google.com/drive/api/v3/reference

The adapter is **single-use** per LLM-tool invocation.  The factory
hands it a fresh access_token; on completion the instance is
discarded.  No long-lived state, no token caching inside the adapter —
caching lives one layer up (the ``cloud_connections`` row).

Methods correspond 1:1 to the ``CloudIntegration`` protocol; LLM tool
naming (``drive_list``, ``drive_read`` etc.) is set up in
``integrations.tools``.
"""

from __future__ import annotations

import io
import json
from datetime import datetime
from typing import Any
from urllib.parse import quote

import httpx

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


_DRIVE_BASE = "https://www.googleapis.com/drive/v3"
_DRIVE_UPLOAD = "https://www.googleapis.com/upload/drive/v3"
_USERINFO_URL = "https://www.googleapis.com/oauth2/v3/userinfo"
_DEFAULT_TIMEOUT = httpx.Timeout(20.0, connect=5.0)

# Files larger than this get a binary handoff (file_delivery tool) instead
# of being inlined as text.  10 MiB is a generous LLM-friendly cap.
_INLINE_TEXT_MAX_BYTES = 10 * 1024 * 1024

# MIME types Drive treats as Google Docs / Sheets / Slides — they need
# `files.export` rather than `files.get?alt=media`.
_GOOGLE_EXPORT_MAP: dict[str, str] = {
    "application/vnd.google-apps.document": "text/plain",
    "application/vnd.google-apps.spreadsheet": "text/csv",
    "application/vnd.google-apps.presentation": "text/plain",
    "application/vnd.google-apps.script": "application/vnd.google-apps.script+json",
}

# Plain text MIME types that decode cleanly into UTF-8.
_TEXT_PREFIXES = (
    "text/",
    "application/json",
    "application/xml",
    "application/x-yaml",
)


@register_provider
class GoogleDriveAdapter:
    """``CloudIntegration``-compatible Drive client."""

    provider: str = "gdrive"
    kind: ProviderKind = "storage"
    scopes: tuple[str, ...] = (
        "https://www.googleapis.com/auth/drive.readonly",
        "https://www.googleapis.com/auth/drive.file",
    )

    def __init__(
        self,
        *,
        access_token: str,
        config: ProviderConfig,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._access_token = access_token
        self._config = config
        self._http = http_client  # may be None — we lazily build one

    # ------------------ public CloudIntegration API ----------------------

    async def list_resources(
        self, parent_id: str | None = None, *, limit: int = 100
    ) -> list[CloudFile]:
        """List children of ``parent_id`` (Drive folder id) or the root.

        Drive's ``files.list`` is flat-with-filter; we use the
        ``'parent' in parents`` predicate to get the children of a
        single folder.  ``parent_id=None`` → root (``"root"`` alias).
        """
        q = f"'{parent_id or 'root'}' in parents and trashed = false"
        params = {
            "q": q,
            "pageSize": str(max(1, min(limit, 1000))),
            "fields": (
                "files(id,name,mimeType,size,modifiedTime,webViewLink,parents)"
            ),
        }
        data = await self._get_json(f"{_DRIVE_BASE}/files", params=params)
        return [_to_cloud_file(f) for f in data.get("files", [])]

    async def read_resource(self, resource_id: str) -> CloudReadResult:
        """Fetch metadata + content.  For native Google Docs/Sheets/
        Slides we use ``files.export`` with a sensible MIME; for plain
        files we use ``files.get?alt=media``.

        Binary files larger than ``_INLINE_TEXT_MAX_BYTES`` and any
        non-textual binary return ``text=None`` + ``binary_url`` set,
        signalling the LLM tool layer to hand off to the file-delivery
        path."""
        meta = await self._get_json(
            f"{_DRIVE_BASE}/files/{quote(resource_id)}",
            params={
                "fields": (
                    "id,name,mimeType,size,modifiedTime,webViewLink,parents"
                )
            },
        )
        cloud_file = _to_cloud_file(meta)
        mime = meta.get("mimeType", "")

        # Google-native doc → export.
        if mime in _GOOGLE_EXPORT_MAP:
            export_mime = _GOOGLE_EXPORT_MAP[mime]
            resp = await self._get(
                f"{_DRIVE_BASE}/files/{quote(resource_id)}/export",
                params={"mimeType": export_mime},
            )
            text = _maybe_text(resp.content, export_mime)
            return CloudReadResult(
                file=cloud_file,
                text=text,
                binary_url=cloud_file.web_url if text is None else None,
            )

        # Binary / plain file → media download.
        size = cloud_file.size_bytes or 0
        if size > _INLINE_TEXT_MAX_BYTES:
            return CloudReadResult(
                file=cloud_file,
                text=None,
                binary_url=cloud_file.web_url,
            )

        resp = await self._get(
            f"{_DRIVE_BASE}/files/{quote(resource_id)}",
            params={"alt": "media"},
        )
        text = _maybe_text(resp.content, mime)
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
        """Create a new file under ``parent_id`` via Drive's multipart
        upload (``uploadType=multipart``).  Mime is sniffed if not
        given; defaults to ``application/octet-stream``."""
        mime = mime_type or _sniff_mime(name, content)
        metadata = {
            "name": name,
            "parents": [parent_id] if parent_id != "root" else [],
            "mimeType": mime,
        }
        boundary = "kycai-drive-upload-boundary"
        body = _build_multipart_related(
            metadata=metadata, content=content, mime=mime, boundary=boundary
        )
        headers = {
            "Authorization": f"Bearer {self._access_token}",
            "Content-Type": f"multipart/related; boundary={boundary}",
        }
        client = self._http or httpx.AsyncClient(timeout=_DEFAULT_TIMEOUT)
        close_after = self._http is None
        try:
            resp = await client.post(
                f"{_DRIVE_UPLOAD}/files",
                params={"uploadType": "multipart"},
                content=body,
                headers=headers,
            )
        finally:
            if close_after:
                await client.aclose()

        _raise_on_error(resp)
        return _to_cloud_file(resp.json())

    async def search(
        self, query: str, *, limit: int = 20
    ) -> list[CloudFile]:
        """Full-text search across the user's Drive (excluding trash).

        Drive's ``q`` syntax requires quoting the query payload; we
        escape embedded single quotes so the predicate stays
        well-formed even with adversarial input."""
        safe = query.replace("'", "\\'")
        q = f"fullText contains '{safe}' and trashed = false"
        params = {
            "q": q,
            "pageSize": str(max(1, min(limit, 100))),
            "fields": (
                "files(id,name,mimeType,size,modifiedTime,webViewLink)"
            ),
        }
        data = await self._get_json(f"{_DRIVE_BASE}/files", params=params)
        return [_to_cloud_file(f) for f in data.get("files", [])]

    async def get_usage(self) -> CloudUsage:
        """``about.get`` returns ``storageQuota`` for the user."""
        data = await self._get_json(
            f"{_DRIVE_BASE}/about",
            params={"fields": "storageQuota"},
        )
        q = data.get("storageQuota", {})
        try:
            used = int(q.get("usage", "0"))
        except (TypeError, ValueError):
            used = 0
        total: int | None = None
        raw_total = q.get("limit")
        if raw_total not in (None, "", "0"):
            try:
                total = int(raw_total)
            except (TypeError, ValueError):
                total = None
        return CloudUsage(used_bytes=used, total_bytes=total)

    # ------------------ provider-specific extras --------------------------

    @classmethod
    async def fetch_account_info(
        cls,
        *,
        access_token: str,
        http_client: httpx.AsyncClient | None = None,
    ) -> tuple[str, str | None]:
        """Resolve ``(account_id, account_label)`` from Google's
        userinfo endpoint.  Used at OAuth-callback time so the
        ``cloud_connections`` row gets a stable Google ``sub`` rather
        than the placeholder hash."""
        client = http_client or httpx.AsyncClient(timeout=_DEFAULT_TIMEOUT)
        close_after = http_client is None
        try:
            resp = await client.get(
                _USERINFO_URL,
                headers={"Authorization": f"Bearer {access_token}"},
            )
        finally:
            if close_after:
                await client.aclose()
        if resp.status_code >= 400:
            raise IntegrationError(
                f"userinfo: HTTP {resp.status_code}: {resp.text[:200]}"
            )
        data = resp.json()
        return str(data.get("sub", "")), data.get("email")

    # ------------------ internals ----------------------------------------

    async def _get(
        self, url: str, *, params: dict[str, Any] | None = None
    ) -> httpx.Response:
        client = self._http or httpx.AsyncClient(timeout=_DEFAULT_TIMEOUT)
        close_after = self._http is None
        try:
            resp = await client.get(
                url,
                params=params,
                headers={"Authorization": f"Bearer {self._access_token}"},
            )
        finally:
            if close_after:
                await client.aclose()
        _raise_on_error(resp)
        return resp

    async def _get_json(
        self, url: str, *, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        resp = await self._get(url, params=params)
        return resp.json()


# ----------------------------- helpers -------------------------------------


def _to_cloud_file(data: dict[str, Any]) -> CloudFile:
    mime = data.get("mimeType", "")
    is_folder = mime == "application/vnd.google-apps.folder"
    raw_size = data.get("size")
    size: int | None
    try:
        size = int(raw_size) if raw_size is not None else None
    except (TypeError, ValueError):
        size = None
    modified: datetime | None = None
    if data.get("modifiedTime"):
        try:
            modified = datetime.fromisoformat(
                data["modifiedTime"].replace("Z", "+00:00")
            )
        except ValueError:
            modified = None
    return CloudFile(
        id=data["id"],
        name=data.get("name", ""),
        path=None,
        size_bytes=size,
        mime_type=mime or None,
        is_folder=is_folder,
        modified_at=modified,
        web_url=data.get("webViewLink"),
    )


def _maybe_text(content: bytes, mime: str) -> str | None:
    """Return UTF-8 text if the MIME is textual and content decodes
    cleanly; else ``None``."""
    if not any(mime.startswith(p) for p in _TEXT_PREFIXES):
        return None
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _sniff_mime(name: str, content: bytes) -> str:
    """Coarse MIME guess from extension; defaults to octet-stream."""
    lower = name.lower()
    if lower.endswith(".txt"):
        return "text/plain; charset=utf-8"
    if lower.endswith(".md"):
        return "text/markdown; charset=utf-8"
    if lower.endswith(".json"):
        return "application/json"
    if lower.endswith(".csv"):
        return "text/csv; charset=utf-8"
    if lower.endswith(".html"):
        return "text/html; charset=utf-8"
    if lower.endswith(".pdf"):
        return "application/pdf"
    return "application/octet-stream"


def _build_multipart_related(
    *, metadata: dict[str, Any], content: bytes, mime: str, boundary: str
) -> bytes:
    """Drive v3 ``multipart/related`` upload body.

    Format (RFC 2387):

        --boundary
        Content-Type: application/json; charset=UTF-8

        <metadata json>
        --boundary
        Content-Type: <content mime>

        <content bytes>
        --boundary--
    """
    crlf = b"\r\n"
    buf = io.BytesIO()
    buf.write(f"--{boundary}".encode())
    buf.write(crlf)
    buf.write(b"Content-Type: application/json; charset=UTF-8")
    buf.write(crlf + crlf)
    buf.write(json.dumps(metadata).encode("utf-8"))
    buf.write(crlf)
    buf.write(f"--{boundary}".encode())
    buf.write(crlf)
    buf.write(f"Content-Type: {mime}".encode())
    buf.write(crlf + crlf)
    buf.write(content)
    buf.write(crlf)
    buf.write(f"--{boundary}--".encode())
    buf.write(crlf)
    return buf.getvalue()


def _raise_on_error(resp: httpx.Response) -> None:
    if resp.status_code < 400:
        return
    try:
        body = resp.json()
        err = body.get("error", {})
        msg = err.get("message") if isinstance(err, dict) else str(err)
    except (ValueError, KeyError):
        msg = resp.text[:300]
    if resp.status_code == 401:
        raise IntegrationUnavailable(
            f"drive: 401 — access token rejected ({msg})"
        )
    if resp.status_code == 403:
        raise IntegrationUnavailable(
            f"drive: 403 — insufficient scope or quota ({msg})"
        )
    raise IntegrationError(
        f"drive: HTTP {resp.status_code}: {msg}"
    )
