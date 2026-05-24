"""Redis-backed conversation history.

Key: chat:history:{tid} — JSON list of {role, content}.

Redis is a soft dependency of the chat turn: when it's unreachable we
degrade to "no history" rather than crashing the Telegram update. The
user still gets an answer, they just lose multi-turn context until
Redis is back. All writes are best-effort and swallow connection
errors so a brief Redis outage doesn't drop the reply on the floor.
"""

from __future__ import annotations

import json
from typing import Any

import structlog

log = structlog.get_logger(__name__)


def _key(tid: int) -> str:
    return f"chat:history:{tid}"


def _is_connection_error(exc: Exception) -> bool:
    """Catch both the aioredis family and redis-py's ConnectionError."""
    return isinstance(exc, ConnectionError) or type(exc).__name__ in {
        "ConnectionError",
        "TimeoutError",
        "BusyLoadingError",
    }


async def load_history(redis: Any, tid: int) -> list[dict[str, str]]:
    """Return the conversation history for *tid* as a list of messages.

    Returns ``[]`` on Redis connection failure so the caller can still
    answer (without multi-turn context).
    """
    try:
        raw = await redis.get(_key(tid))
    except Exception as exc:  # noqa: BLE001
        if _is_connection_error(exc):
            log.warning("history.load.redis_unreachable", tid=tid, error=str(exc))
            return []
        raise
    return json.loads(raw) if raw else []


async def append_message(
    redis: Any,
    tid: int,
    role: str,
    content: str,
    *,
    session_factory: Any = None,
    plan: str = "free",
) -> None:
    """Append a single message to the conversation history.

    When *session_factory* is supplied (Phase 16) the message is
    *also* persisted to the user's active chat row in
    ``chat_messages`` so the recall tool can search it later.
    Legacy callers that only pass ``redis`` keep the previous
    Redis-only behaviour.

    Best-effort on the Redis side — connection errors are logged
    and swallowed. DB persistence is best-effort too: a single
    failed turn won't drop the user's reply.
    """
    try:
        history = await load_history(redis, tid)
        history.append({"role": role, "content": content})
        await redis.set(_key(tid), json.dumps(history, ensure_ascii=False))
    except Exception as exc:  # noqa: BLE001
        if _is_connection_error(exc):
            log.warning("history.append.redis_unreachable", tid=tid, error=str(exc))
        else:
            raise

    if session_factory is None:
        return
    try:
        from kycai.chats.repository import (
            append_message as _db_append,
            get_or_create_active,
        )

        async with session_factory() as session:
            chat = await get_or_create_active(session, tid, plan=plan)
            await _db_append(
                session,
                tid=tid,
                chat_id=chat.id,
                role=role,
                content=content,
            )
            await session.commit()
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "history.db_append_failed",
            tid=tid, error=str(exc),
        )


async def reload_for_active_chat(
    redis: Any,
    tid: int,
    session_factory: Any,
    *,
    limit: int = 50,
) -> None:
    """Replace Redis cache with the active chat's tail from DB.

    Called by the ``/chat`` switcher: after flipping
    ``user_profiles.active_chat_id`` we clear the existing Redis
    key and repopulate from ``load_recent`` so the next turn picks
    up the new conversation, not the previous one's tail.
    """
    try:
        from kycai.chats.repository import (
            get_or_create_active,
            load_recent,
        )

        async with session_factory() as session:
            chat = await get_or_create_active(session, tid, plan="free")
            history = await load_recent(session, chat.id, limit=limit)
            await session.commit()
        try:
            await redis.set(
                _key(tid), json.dumps(history, ensure_ascii=False),
            )
        except Exception as exc:  # noqa: BLE001
            if _is_connection_error(exc):
                log.warning(
                    "history.reload.redis_unreachable",
                    tid=tid, error=str(exc),
                )
            else:
                raise
    except Exception as exc:  # noqa: BLE001
        log.warning("history.reload_failed", tid=tid, error=str(exc))


async def clear_history(redis: Any, tid: int) -> None:
    """Delete the entire conversation history for *tid*."""
    try:
        await redis.delete(_key(tid))
    except Exception as exc:  # noqa: BLE001
        if _is_connection_error(exc):
            log.warning("history.clear.redis_unreachable", tid=tid, error=str(exc))
            return
        raise


async def trim_history(redis: Any, tid: int, max_messages: int = 20) -> None:
    """Keep only the last *max_messages* in history."""
    try:
        history = await load_history(redis, tid)
        if len(history) > max_messages:
            await redis.set(
                _key(tid),
                json.dumps(history[-max_messages:], ensure_ascii=False),
            )
    except Exception as exc:  # noqa: BLE001
        if _is_connection_error(exc):
            log.warning("history.trim.redis_unreachable", tid=tid, error=str(exc))
            return
        raise
