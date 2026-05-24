"""Per-message reply context cache.

When the bot ships a document (file_repackage / coder_reply /
build_file delivery), the document's content originates from an
assistant turn that ALSO lives in chat history. But once the user
sends a few more messages, that turn is no longer ``history[-1]`` —
so a follow-up "переделай в тхт и пришли мне" addressed to the OLD
document via Telegram's *Reply* feature would otherwise pick up an
unrelated recent reply instead.

This module stores ``assistant_msg:<tid>:<telegram_message_id>``
entries in Redis with a one-week TTL. handlers.py reads them when
``message.reply_to_message`` is set, before falling back to chat
history. Bounded by message-id granularity (Telegram message_ids
are unique per chat) so the lookup is O(1).
"""

from __future__ import annotations

from typing import Any

import structlog

log = structlog.get_logger(__name__)

# 7 days: long enough to cover any realistic "I want this in another
# format" follow-up; short enough that stale state doesn't pile up.
_TTL_SECONDS: int = 7 * 24 * 60 * 60

# Hard cap on the cached body. Repackage builds whole-document files,
# but anything past ~80 KB is overshooting the build_file ceiling
# and would just be sliced. 200 KB headroom keeps us safe without
# bloating Redis.
_MAX_BODY_BYTES: int = 200 * 1024


def _key(tid: int, message_id: int) -> str:
    return f"assistant_msg:{tid}:{message_id}"


async def cache_assistant_message(
    redis: Any,
    tid: int,
    message_id: int,
    body: str,
) -> None:
    """Remember that ``body`` is the substantive content the assistant
    turn shipped under Telegram message ``message_id`` for this user.

    Best-effort: any redis failure is logged at WARNING and swallowed.
    No exception ever propagates — caller stays on the happy path.
    """
    if redis is None or message_id is None or not body:
        return
    payload = body[:_MAX_BODY_BYTES]
    try:
        await redis.set(_key(tid, message_id), payload, ex=_TTL_SECONDS)
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "reply_cache.set_failed",
            tid=tid,
            message_id=message_id,
            error=str(exc),
        )


async def get_assistant_message(
    redis: Any,
    tid: int,
    message_id: int,
) -> str | None:
    """Look up the cached body for a Telegram message id; ``None`` on
    miss / failure."""
    if redis is None or message_id is None:
        return None
    try:
        raw = await redis.get(_key(tid, message_id))
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "reply_cache.get_failed",
            tid=tid,
            message_id=message_id,
            error=str(exc),
        )
        return None
    if raw is None:
        return None
    if isinstance(raw, bytes):
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return None
    return str(raw)


__all__ = ["cache_assistant_message", "get_assistant_message"]
