"""Slack adapter — collab class.

Slack's Web API surface is wildly different from a filesystem.  We
implement the generic ``CloudIntegration`` protocol minimally
(``list_resources`` → user's channels, ``read_resource`` → recent
messages of a channel, ``write_resource`` → NotImplementedError) and
expose specialized typed methods for the LLM tools.

API root: ``https://slack.com/api``.  Auth: ``Authorization:
Bearer xoxp-<user-token>``.  Slack returns ``200 OK`` even for logical
errors with ``{"ok": false, "error": "<code>"}`` so this adapter
explicitly checks the ``ok`` flag and raises on a falsy one.

V1 sends as the authorizing user (the human who clicked /connect).  A
bot-token install lives in V2.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx

from kycai.integrations._http_util import (
    DEFAULT_TIMEOUT,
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


_API = "https://slack.com/api"
_PROVIDER_DISPLAY = "Slack"


@dataclass(frozen=True)
class SlackChannel:
    id: str
    name: str
    is_private: bool
    is_member: bool
    purpose: str


@dataclass(frozen=True)
class SlackMessage:
    ts: str  # canonical Slack timestamp (sort key + dedupe key)
    user: str | None
    text: str
    thread_ts: str | None
    permalink: str | None = None


@register_provider
class SlackAdapter:
    provider: str = "slack"
    kind: ProviderKind = "collab"
    scopes: tuple[str, ...] = (
        "channels:read",
        "channels:history",
        "groups:read",
        "groups:history",
        "chat:write",
        "search:read",
        "users:read",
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
        self._access_token = access_token

    # ------------------ generic CloudIntegration ----------------------------

    async def list_resources(
        self, parent_id: str | None = None, *, limit: int = 100
    ) -> list[CloudFile]:
        """Generic surface: return the user's channels as CloudFile
        rows (is_folder=True).  Use ``list_channels`` for the typed
        version."""
        channels = await self.list_channels(limit=limit)
        return [
            CloudFile(
                id=c.id,
                name=c.name,
                path=None,
                size_bytes=None,
                mime_type=None,
                is_folder=True,
                modified_at=None,
                web_url=None,
            )
            for c in channels
        ]

    async def read_resource(self, resource_id: str) -> CloudReadResult:
        """Read the latest 50 messages of a channel."""
        messages = await self.read_messages(channel=resource_id, limit=50)
        text = "\n".join(
            f"[{m.ts}] {m.user or 'unknown'}: {m.text}" for m in messages
        )
        return CloudReadResult(
            file=CloudFile(
                id=resource_id,
                name=resource_id,
                path=None,
                size_bytes=len(text.encode("utf-8")),
                mime_type="text/plain",
                is_folder=False,
                modified_at=datetime.now(UTC),
                web_url=None,
            ),
            text=text,
            binary_url=None,
        )

    async def write_resource(self, **_: Any) -> CloudFile:
        raise NotImplementedError(
            "Slack uses specialised tools — call send_message instead "
            "of write_resource"
        )

    async def search(
        self, query: str, *, limit: int = 20
    ) -> list[CloudFile]:
        """``search.messages``.  Returns matches as CloudFile rows
        with the channel as ``path`` and the message text as ``name``
        (so the generic surface stays usable, even if odd)."""
        data = await self._post_form(
            "search.messages",
            {"query": query, "count": str(max(1, min(limit, 100)))},
        )
        out: list[CloudFile] = []
        for m in data.get("messages", {}).get("matches", []):
            out.append(
                CloudFile(
                    id=m.get("ts", ""),
                    name=m.get("text", "")[:120],
                    path=m.get("channel", {}).get("name"),
                    size_bytes=None,
                    mime_type="text/plain",
                    is_folder=False,
                    modified_at=_ts_to_dt(m.get("ts")),
                    web_url=m.get("permalink"),
                )
            )
        return out

    async def get_usage(self) -> CloudUsage:
        return CloudUsage()  # Slack doesn't expose user-level quota

    # ------------------ typed collab methods ------------------------------

    async def list_channels(
        self,
        *,
        types: str = "public_channel,private_channel",
        limit: int = 100,
    ) -> list[SlackChannel]:
        data = await self._post_form(
            "conversations.list",
            {
                "types": types,
                "limit": str(max(1, min(limit, 1000))),
                "exclude_archived": "true",
            },
        )
        out: list[SlackChannel] = []
        for c in data.get("channels", []):
            out.append(
                SlackChannel(
                    id=c.get("id", ""),
                    name=c.get("name", ""),
                    is_private=bool(c.get("is_private", False)),
                    is_member=bool(c.get("is_member", False)),
                    purpose=(c.get("purpose") or {}).get("value", ""),
                )
            )
        return out

    async def read_messages(
        self,
        *,
        channel: str,
        limit: int = 50,
        oldest_ts: str | None = None,
    ) -> list[SlackMessage]:
        form = {
            "channel": channel,
            "limit": str(max(1, min(limit, 1000))),
        }
        if oldest_ts:
            form["oldest"] = oldest_ts
        data = await self._post_form("conversations.history", form)
        out: list[SlackMessage] = []
        for m in data.get("messages", []):
            out.append(
                SlackMessage(
                    ts=m.get("ts", ""),
                    user=m.get("user"),
                    text=m.get("text", ""),
                    thread_ts=m.get("thread_ts"),
                )
            )
        return out

    async def send_message(
        self,
        *,
        channel: str,
        text: str,
        thread_ts: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"channel": channel, "text": text}
        if thread_ts:
            body["thread_ts"] = thread_ts
        data = await self._post_json("chat.postMessage", body)
        return {
            "ts": data.get("ts"),
            "channel": data.get("channel"),
            "permalink": (data.get("message") or {}).get("permalink"),
        }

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
                f"{_API}/auth.test",
                headers={"Authorization": f"Bearer {access_token}"},
            )
        finally:
            if close_after:
                await client.aclose()
        raise_on_error(resp, provider_display=_PROVIDER_DISPLAY)
        data = resp.json()
        if not data.get("ok", False):
            raise IntegrationUnavailable(
                f"slack auth.test failed: {data.get('error')}"
            )
        return str(data.get("user_id", "")), (
            data.get("user") or data.get("team")
        )

    # ------------------ internals ----------------------------------------

    async def _post_form(
        self, method: str, form: dict[str, str]
    ) -> dict[str, Any]:
        client = self._http or httpx.AsyncClient(timeout=DEFAULT_TIMEOUT)
        close_after = self._http is None
        try:
            resp = await client.post(
                f"{_API}/{method}",
                data=form,
                headers={
                    "Authorization": f"Bearer {self._access_token}",
                    "Content-Type": (
                        "application/x-www-form-urlencoded; charset=utf-8"
                    ),
                },
            )
        finally:
            if close_after:
                await client.aclose()
        return self._check_ok(resp, method)

    async def _post_json(
        self, method: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        client = self._http or httpx.AsyncClient(timeout=DEFAULT_TIMEOUT)
        close_after = self._http is None
        try:
            resp = await client.post(
                f"{_API}/{method}",
                json=payload,
                headers={
                    "Authorization": f"Bearer {self._access_token}",
                    "Content-Type": "application/json; charset=utf-8",
                },
            )
        finally:
            if close_after:
                await client.aclose()
        return self._check_ok(resp, method)

    def _check_ok(self, resp: httpx.Response, method: str) -> dict[str, Any]:
        raise_on_error(resp, provider_display=_PROVIDER_DISPLAY)
        try:
            data = resp.json()
        except ValueError as exc:
            raise IntegrationError(
                f"slack {method}: non-JSON response"
            ) from exc
        if not data.get("ok", False):
            err = data.get("error", "unknown_error")
            if err in ("invalid_auth", "not_authed", "token_revoked"):
                raise IntegrationUnavailable(
                    f"slack {method}: {err}"
                )
            raise IntegrationError(f"slack {method}: {err}")
        return data


# ----------------------------- helpers -------------------------------------


def _ts_to_dt(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromtimestamp(float(ts), tz=UTC)
    except (TypeError, ValueError):
        return None
