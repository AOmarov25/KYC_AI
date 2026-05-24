"""Tests for ``kycai.integrations.slack.SlackAdapter``."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from kycai.integrations.provider_base import (
    IntegrationError,
    IntegrationUnavailable,
)
from kycai.integrations.provider_configs import get_provider_config
from kycai.integrations.slack import SlackAdapter


def _adapter(client: httpx.AsyncClient) -> SlackAdapter:
    return SlackAdapter(
        access_token="xoxp-fake",
        config=get_provider_config("slack"),
        http_client=client,
    )


def _c(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


# ----------------------------- channels -----------------------------------


@pytest.mark.asyncio
async def test_list_channels() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/api/conversations.list"
        # POST + form body
        assert req.method == "POST"
        body = req.content.decode()
        assert "types=" in body
        return httpx.Response(
            200,
            json={
                "ok": True,
                "channels": [
                    {
                        "id": "C001",
                        "name": "general",
                        "is_private": False,
                        "is_member": True,
                        "purpose": {"value": "Team chat"},
                    },
                    {
                        "id": "C002",
                        "name": "random",
                        "is_private": False,
                        "is_member": False,
                        "purpose": {"value": ""},
                    },
                ],
            },
        )

    async with _c(handler) as c:
        chans = await _adapter(c).list_channels()
    assert len(chans) == 2
    assert chans[0].name == "general"
    assert chans[0].is_member is True


# ----------------------------- history ------------------------------------


@pytest.mark.asyncio
async def test_read_messages_passes_channel_and_oldest() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert "conversations.history" in req.url.path
        body = req.content.decode()
        assert "channel=C001" in body
        assert "oldest=1700000000.000" in body
        return httpx.Response(
            200,
            json={
                "ok": True,
                "messages": [
                    {
                        "ts": "1700000001.000",
                        "user": "U001",
                        "text": "hello",
                    },
                    {
                        "ts": "1700000002.000",
                        "user": "U002",
                        "text": "world",
                        "thread_ts": "1700000001.000",
                    },
                ],
            },
        )

    async with _c(handler) as c:
        msgs = await _adapter(c).read_messages(
            channel="C001", oldest_ts="1700000000.000"
        )
    assert len(msgs) == 2
    assert msgs[1].thread_ts == "1700000001.000"


# ----------------------------- send ---------------------------------------


@pytest.mark.asyncio
async def test_send_message_uses_json() -> None:
    seen: dict[str, Any] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["path"] = req.url.path
        seen["body"] = json.loads(req.content.decode())
        seen["ctype"] = req.headers["Content-Type"]
        return httpx.Response(
            200,
            json={
                "ok": True,
                "ts": "1700000003.000",
                "channel": "C001",
                "message": {"permalink": "https://x.slack.com/archives/p"},
            },
        )

    async with _c(handler) as c:
        out = await _adapter(c).send_message(channel="C001", text="hi")
    assert out["ts"] == "1700000003.000"
    assert seen["path"] == "/api/chat.postMessage"
    assert seen["body"]["channel"] == "C001"
    assert seen["body"]["text"] == "hi"
    assert "application/json" in seen["ctype"]


@pytest.mark.asyncio
async def test_send_message_thread_ts() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode())
        assert body["thread_ts"] == "1700000000.000"
        return httpx.Response(
            200, json={"ok": True, "ts": "1700000004.000"}
        )

    async with _c(handler) as c:
        await _adapter(c).send_message(
            channel="C001", text="reply", thread_ts="1700000000.000"
        )


# ----------------------------- search -------------------------------------


@pytest.mark.asyncio
async def test_search() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "ok": True,
                "messages": {
                    "matches": [
                        {
                            "ts": "1700000005.000",
                            "text": "an important note",
                            "channel": {"name": "general"},
                            "permalink": "https://x.slack.com/p1",
                        }
                    ]
                },
            },
        )

    async with _c(handler) as c:
        hits = await _adapter(c).search("note")
    assert len(hits) == 1
    assert hits[0].path == "general"


# ----------------------------- auth -----------------------------------------


@pytest.mark.asyncio
async def test_fetch_account_info_ok() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/api/auth.test"
        return httpx.Response(
            200,
            json={
                "ok": True,
                "user_id": "U001",
                "user": "alice",
                "team": "Acme",
            },
        )

    async with _c(handler) as c:
        uid, label = await SlackAdapter.fetch_account_info(
            access_token="x", http_client=c
        )
    assert uid == "U001"
    assert label == "alice"


@pytest.mark.asyncio
async def test_invalid_auth_surfaces_unavailable() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"ok": False, "error": "invalid_auth"}
        )

    async with _c(handler) as c:
        with pytest.raises(IntegrationUnavailable):
            await _adapter(c).list_channels()


@pytest.mark.asyncio
async def test_other_slack_error_surfaces_integration_error() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"ok": False, "error": "ratelimited"}
        )

    async with _c(handler) as c:
        with pytest.raises(IntegrationError):
            await _adapter(c).list_channels()


@pytest.mark.asyncio
async def test_write_resource_raises() -> None:
    async with _c(lambda r: httpx.Response(500)) as c:
        with pytest.raises(NotImplementedError):
            await _adapter(c).write_resource(
                parent_id="C001", name="x", content=b"y"
            )


def test_adapter_registered() -> None:
    from kycai.integrations.provider_base import get_provider_class
    assert get_provider_class("slack") is SlackAdapter
