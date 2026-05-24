"""Inbound-attachment stash: hold the bytes a user just sent over
Telegram so the agent loop can hand them off to a cloud / sandbox /
note tool by reference.

Mirror of :mod:`kycai.tools.file_delivery` but going the other
direction: the Telegram media handler stashes the uploaded blob
*before* invoking ``handle_tooled_conversation``; tool executors
look it up by ``attachment_ref`` instead of trying to receive raw
bytes through the JSON tool-call boundary.

Encoding: bytes are base64-encoded inside a JSON envelope. TTL is
short (5 min) — if the agent loop never references the attachment
the entry expires harmlessly.
"""

from __future__ import annotations

import base64
import json
import secrets
from typing import Any, Final

import structlog

log = structlog.get_logger(__name__)

ATTACHMENT_TTL_SECONDS: Final[int] = 300  # 5 minutes
MAX_ATTACHMENT_BYTES: Final[int] = 50 * 1024 * 1024  # 50 MB matches Telegram bot cap


def _key(user_tag: str, ref: str) -> str:
    return f"kycai:attachment:{user_tag}:{ref}"


async def stash_attachment(
    redis: Any,
    user_tag: str,
    *,
    payload: bytes,
    filename: str,
    mime: str | None,
) -> str | None:
    """Store *payload* in Redis under a fresh ref. Returns the ref or
    None on failure / oversize blob.

    The ref is a short URL-safe random token; the agent sees it as an
    opaque handle (``att_<token>``) it must echo back to the upload
    tool.
    """
    if redis is None:
        return None
    if len(payload) > MAX_ATTACHMENT_BYTES:
        return None
    ref = f"att_{secrets.token_urlsafe(8)}"
    entry = json.dumps(
        {
            "filename": filename,
            "mime": mime or "application/octet-stream",
            "payload_b64": base64.b64encode(payload).decode("ascii"),
        },
        ensure_ascii=False,
    )
    try:
        await redis.set(_key(user_tag, ref), entry, ex=ATTACHMENT_TTL_SECONDS)
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "attachment_stash.put_failed",
            user_tag=user_tag,
            ref=ref,
            error=str(exc),
        )
        return None
    return ref


async def fetch_attachment(
    redis: Any,
    user_tag: str,
    ref: str,
) -> dict[str, Any] | None:
    """Return ``{"filename", "mime", "payload"}`` or None if missing /
    expired. The entry is **not** deleted — a tool may want to upload
    the same blob to multiple destinations within one turn.
    """
    if redis is None or not ref:
        return None
    try:
        raw = await redis.get(_key(user_tag, ref))
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "attachment_stash.get_failed",
            user_tag=user_tag,
            ref=ref,
            error=str(exc),
        )
        return None
    if raw is None:
        return None
    try:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        data = json.loads(raw)
        return {
            "filename": data["filename"],
            "mime": data.get("mime", "application/octet-stream"),
            "payload": base64.b64decode(data["payload_b64"]),
        }
    except (KeyError, ValueError, TypeError) as exc:
        log.warning(
            "attachment_stash.decode_failed",
            user_tag=user_tag,
            ref=ref,
            error=str(exc),
        )
        return None
