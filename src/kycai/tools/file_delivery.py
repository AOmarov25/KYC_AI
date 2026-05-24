"""Pending-file queue: stash bytes built by ``build_file`` so the
Telegram handler can drain them after the LLM turn finishes.

The agent loop is purely text-in / text-out — its return value is the
synthesised model reply. To ship a binary blob alongside that reply
without changing the loop's signature, the file builder executor
writes the bytes to Redis under a per-user list key with a short TTL.
The Telegram handler reads + clears that list after
``handle_tooled_conversation`` returns and ``answer_document``s each
entry.

Encoding: bytes are base64-encoded inside the JSON list element so the
Redis value remains a single round-trippable string. TTL is short (5
minutes) — if the handler crashes after the build but before the send,
the entry expires rather than lingering.
"""

from __future__ import annotations

import base64
import json
from typing import Any, Final

import structlog

log = structlog.get_logger(__name__)

QUEUE_TTL_SECONDS: Final[int] = 300   # 5 minutes
QUEUE_MAX_PER_USER: Final[int] = 8     # cap so a buggy agent loop can't OOM Redis


def _key(user_tag: str) -> str:
    """Per-user list key. ``user_tag`` is whatever the agent loop sees
    as ``user_id`` — typically ``tg:<int>`` for Telegram users."""
    return f"kycai:pending_files:{user_tag}"


async def enqueue_file(
    redis: Any,
    user_tag: str,
    *,
    payload: bytes,
    filename: str,
    mime: str,
    caption: str | None = None,
) -> bool:
    """Push *payload* onto the pending-files list. Returns True on success.

    Cap ``QUEUE_MAX_PER_USER`` per user — an LLM that loops calling
    ``build_file`` shouldn't be able to fill Redis. The cap is enforced
    by checking ``llen`` before pushing; the rejected enqueue surfaces
    back through the executor as ``queue_full``.
    """
    if redis is None:
        return False
    key = _key(user_tag)
    try:
        if await redis.llen(key) >= QUEUE_MAX_PER_USER:
            return False
        entry = json.dumps(
            {
                "filename": filename,
                "mime": mime,
                "caption": caption or "",
                "data_b64": base64.b64encode(payload).decode("ascii"),
            },
            ensure_ascii=False,
        )
        await redis.rpush(key, entry)
        await redis.expire(key, QUEUE_TTL_SECONDS)
        return True
    except Exception as exc:  # pragma: no cover - defensive
        log.warning("file_queue.enqueue_failed", user_tag=user_tag, error=str(exc))
        return False


async def drain_files(redis: Any, user_tag: str) -> list[dict[str, Any]]:
    """Pop everything from the user's pending-files queue.

    Returns a list of ``{"filename", "mime", "caption", "payload"}``
    dicts where ``payload`` is the raw bytes (already base64-decoded).
    Empty list if the queue doesn't exist.
    """
    if redis is None:
        return []
    key = _key(user_tag)
    out: list[dict[str, Any]] = []
    try:
        # LPOP-until-empty pattern; with the QUEUE_MAX_PER_USER cap in
        # place the loop bound is small.
        for _ in range(QUEUE_MAX_PER_USER + 4):
            raw = await redis.lpop(key)
            if raw is None:
                break
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8", errors="replace")
            try:
                obj = json.loads(raw)
                payload = base64.b64decode(obj["data_b64"])
            except Exception as exc:  # pragma: no cover
                log.warning("file_queue.decode_failed", error=str(exc))
                continue
            out.append(
                {
                    "filename": obj.get("filename") or "file",
                    "mime": obj.get("mime") or "application/octet-stream",
                    "caption": obj.get("caption") or "",
                    "payload": payload,
                }
            )
    except Exception as exc:  # pragma: no cover - defensive
        log.warning("file_queue.drain_failed", user_tag=user_tag, error=str(exc))
    return out


__all__ = [
    "QUEUE_TTL_SECONDS",
    "QUEUE_MAX_PER_USER",
    "drain_files",
    "enqueue_file",
]
