"""LLM-driven helpers for chat lifecycle (Phase 16).

Two cheap one-shot calls live here:

* :func:`auto_title` — fired after a chat reaches 2-3 messages
  (handler decides when). Asks the reasoning model for a 3-7 word
  topic title. The model is told to output JSON ONLY so we can
  parse without prose-stripping.
* :func:`summarise_for_switch` — when the user flips to a different
  chat we render a 2-3 sentence digest of the OUTGOING chat for
  display + later recall use.

Both are best-effort: a failure logs and returns a sane fallback
(empty string for summary; ``"Untitled"`` for title) so a model
hiccup never blocks the user's actual reply.
"""

from __future__ import annotations

import json
import re
from typing import Any

import structlog

from kycai.llm.lite_client import handle_streaming

log = structlog.get_logger(__name__)


_TITLE_SYSTEM = (
    "You are titling a chat thread. Read the first few messages "
    "and produce a SHORT topic title — 3 to 7 words, no quotes, no "
    "punctuation, in the user's language (Russian if the messages "
    "are in Russian, English otherwise).\n"
    "Output JSON ONLY:\n"
    '  {"title": "<short title>"}'
)

_SUMMARY_SYSTEM = (
    "You are writing a short digest of a chat the user is leaving. "
    "Produce 2-3 sentences in the user's language summarising what "
    "was discussed and any decisions reached. Be specific (mention "
    "key topics / numbers / names that came up) but terse — total "
    "≤ 400 chars.\n"
    "Output JSON ONLY:\n"
    '  {"summary": "<the digest>"}'
)


_JSON_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL)


def _strip_fence(text: str) -> str:
    m = _JSON_FENCE_RE.match(text or "")
    return m.group(1) if m else (text or "").strip()


async def _json_call(
    *, system: str, user_text: str, user_id: str, api_key: str | None,
    role: str = "reasoning",
) -> dict[str, Any]:
    parts: list[str] = []
    async for chunk in handle_streaming(
        user_text, role,
        history=[{"role": "system", "content": system}],
        api_key=api_key, user_id=user_id,
    ):
        parts.append(chunk)
    raw = _strip_fence("".join(parts))
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        m = re.search(r"\{[\s\S]*\}", raw)
        if m:
            try:
                return json.loads(m.group(0))
            except json.JSONDecodeError:
                pass
    return {}


async def auto_title(
    *,
    messages: list[dict[str, str]],
    user_id: str,
    api_key: str | None,
) -> str:
    """Pick a topic title for a fresh chat from its first 2-3
    messages. Returns ``"Untitled"`` on any failure."""
    if not messages:
        return "Untitled"
    convo = "\n".join(
        f"{m.get('role', '?')}: {m.get('content', '')[:500]}"
        for m in messages[:6]
    )
    try:
        out = await _json_call(
            system=_TITLE_SYSTEM,
            user_text="Conversation so far:\n" + convo,
            user_id=user_id, api_key=api_key,
        )
    except Exception as exc:  # noqa: BLE001
        log.debug("chats.auto_title_failed", error=str(exc))
        return "Untitled"
    title = str(out.get("title") or "").strip()
    if not title:
        return "Untitled"
    # Defensive cleanup — strip stray quotes / trailing punctuation.
    title = title.strip("\"'.…—-")
    return title[:120] or "Untitled"


async def summarise_for_switch(
    *,
    messages: list[dict[str, str]],
    user_id: str,
    api_key: str | None,
) -> str:
    """Produce a 2-3 sentence digest of *messages*. Empty string on
    failure / empty input — caller decides whether to render."""
    if not messages:
        return ""
    convo = "\n".join(
        f"{m.get('role', '?')}: {m.get('content', '')[:1000]}"
        for m in messages[-30:]
    )
    try:
        out = await _json_call(
            system=_SUMMARY_SYSTEM,
            user_text="Chat to summarise:\n" + convo,
            user_id=user_id, api_key=api_key,
        )
    except Exception as exc:  # noqa: BLE001
        log.debug("chats.summarise_failed", error=str(exc))
        return ""
    return str(out.get("summary") or "").strip()[:600]


async def maybe_auto_title_active(
    *,
    tid: int,
    plan: str,
    session_factory: Any,
) -> None:
    """Auto-name the active chat once it has accumulated 4+ messages.

    Best-effort: any failure is logged at debug. Skipped when the
    chat already has a title, has fewer than 4 messages, or is
    flagged ``is_temporary`` (the row is hard-deleted on switch, so
    spending tokens on a title is wasted).

    Called from every persistence path — ``/ask``/``/code``/``/think``
    (via :func:`kycai.telegram.ai_commands._persist_turn`) and the
    plain-text handler in :mod:`kycai.telegram.handlers`. Without
    this single entry point the natural-conversation flow leaves
    chats permanently untitled.
    """
    if session_factory is None:
        return
    try:
        from kycai.chats.repository import (
            get_or_create_active,
            load_recent,
            rename_chat,
        )
        from kycai.llm.tenancy import get_user_key
        from kycai.profile.service import get_or_create_user

        async with session_factory() as session:
            chat = await get_or_create_active(session, tid, plan=plan)
            if (
                chat.title is not None
                or chat.message_count < 4
                or getattr(chat, "is_temporary", False)
            ):
                return
            msgs = await load_recent(session, chat.id, limit=6)
            user = await get_or_create_user(session, tid)
            api_key = await get_user_key(user)
            title = await auto_title(
                messages=msgs,
                user_id=f"tg:{tid}",
                api_key=api_key,
            )
            if title and title != "Untitled":
                await rename_chat(session, tid, chat.id, title)
                await session.commit()
                log.info(
                    "chats.auto_titled",
                    tid=tid, chat_id=str(chat.id), title=title,
                )
    except Exception as exc:  # noqa: BLE001
        log.debug("chats.maybe_auto_title_failed", tid=tid, error=str(exc))


__all__ = ["auto_title", "maybe_auto_title_active", "summarise_for_switch"]
