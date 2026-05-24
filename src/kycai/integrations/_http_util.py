"""Small shared helpers used by every storage-provider adapter.

Each provider has its own response shape, but the *plumbing* — issuing
an authenticated request, mapping 401/403 to ``IntegrationUnavailable``,
deciding when content is text-decodable, capping inline binary size — is
identical.  Centralising it keeps the adapters under 300 LOC each.
"""

from __future__ import annotations

from typing import Any

import httpx

from kycai.integrations.provider_base import (
    IntegrationError,
    IntegrationUnavailable,
)


DEFAULT_TIMEOUT = httpx.Timeout(20.0, connect=5.0)

# Adapters share this inline-text ceiling.  Larger or non-textual files
# return a binary_url for the file-delivery handoff.
INLINE_TEXT_MAX_BYTES = 10 * 1024 * 1024  # 10 MiB

TEXT_MIME_PREFIXES = (
    "text/",
    "application/json",
    "application/xml",
    "application/x-yaml",
    "application/javascript",
    "application/x-www-form-urlencoded",
)


def is_text_mime(mime: str) -> bool:
    return any(mime.startswith(p) for p in TEXT_MIME_PREFIXES)


def maybe_text(content: bytes, mime: str) -> str | None:
    if not is_text_mime(mime):
        return None
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        return None


def raise_on_error(
    resp: httpx.Response,
    *,
    provider_display: str,
    auth_token_label: str = "access token",
) -> None:
    """Common 401/403/4xx → typed exception mapping.

    Concrete adapters call this immediately after every HTTP call so
    that the tool layer sees a uniform error surface.
    """
    if resp.status_code < 400:
        return
    try:
        body = resp.json()
        if isinstance(body, dict):
            msg = (
                body.get("error_description")
                or body.get("message")
                or body.get("error")
                or body.get("error_summary")
            )
            if isinstance(msg, dict):
                msg = msg.get("message") or msg.get("error")
        else:
            msg = str(body)
    except ValueError:
        msg = resp.text[:300]
    label = provider_display
    if resp.status_code == 401:
        raise IntegrationUnavailable(
            f"{label}: 401 — {auth_token_label} rejected ({msg})"
        )
    if resp.status_code == 403:
        raise IntegrationUnavailable(
            f"{label}: 403 — insufficient scope ({msg})"
        )
    raise IntegrationError(
        f"{label}: HTTP {resp.status_code}: {msg}"
    )


class AuthedJSONClient:
    """Tiny wrapper around ``httpx.AsyncClient`` that injects the
    ``Authorization: Bearer <token>`` header and a JSON Accept on every
    call, then funnels responses through ``raise_on_error``."""

    def __init__(
        self,
        *,
        access_token: str,
        provider_display: str,
        http_client: httpx.AsyncClient | None = None,
        timeout: httpx.Timeout | None = None,
    ) -> None:
        self._token = access_token
        self._display = provider_display
        self._http = http_client
        self._timeout = timeout or DEFAULT_TIMEOUT

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        h = {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/json",
        }
        if extra:
            h.update(extra)
        return h

    async def request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
        content: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        client = self._http or httpx.AsyncClient(timeout=self._timeout)
        close_after = self._http is None
        try:
            resp = await client.request(
                method,
                url,
                params=params,
                json=json,
                content=content,
                headers=self._headers(headers),
            )
        finally:
            if close_after:
                await client.aclose()
        raise_on_error(resp, provider_display=self._display)
        return resp

    async def get(self, url: str, **kw: Any) -> httpx.Response:
        return await self.request("GET", url, **kw)

    async def post(self, url: str, **kw: Any) -> httpx.Response:
        return await self.request("POST", url, **kw)

    async def put(self, url: str, **kw: Any) -> httpx.Response:
        return await self.request("PUT", url, **kw)

    async def get_json(self, url: str, **kw: Any) -> dict[str, Any]:
        resp = await self.get(url, **kw)
        return resp.json()

    async def post_json(self, url: str, **kw: Any) -> dict[str, Any]:
        resp = await self.post(url, **kw)
        return resp.json()
