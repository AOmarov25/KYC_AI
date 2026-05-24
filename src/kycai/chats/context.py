"""Context prompts for chats and projects — Phase 18.

Per the spec: "Контекст промт - это как систем промт, только для
конкретного чата и/или проекта". Two columns
(``user_chats.context_prompt`` + ``projects.context_prompt``),
both user-editable, both injected into the system prompt under
clearly-labelled headers below the bot's own rules and above the
``/memory`` USER PREFERENCES block.

Hierarchy at runtime (highest to lowest priority):
  1. Bot's main system prompt (the rules)
  2. Caller-supplied extra_system (profile + RAG + vault)
  3. PROJECT CONTEXT (per-project prompt, if active project)
  4. CHAT CONTEXT (per-chat prompt, if active chat has one)
  5. USER PREFERENCES (/memory) (lowest)

Why both project and chat? Useful when the user has a long-running
project (e.g. "I'm writing a novel set in 1920s Berlin — every
chat in this project should treat me as the author") and inside it
specific chats with extra scope ("this thread is the antagonist's
backstory only — give me dark, gritty tone").

Cap is 4000 chars per prompt, same as ``/memory`` — keeps token
cost bounded.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from kycai.db.models import Project, UserChat


CONTEXT_PROMPT_MAX_CHARS: int = 4000


class ContextPromptTooLong(Exception):
    def __init__(self, current_size: int, cap: int = CONTEXT_PROMPT_MAX_CHARS) -> None:
        super().__init__(f"{current_size} > cap {cap}")
        self.current_size = current_size
        self.cap = cap


# --- chat-level ----------------------------------------------------------


async def get_chat_context(
    session: AsyncSession, chat_id: uuid.UUID,
) -> str | None:
    res = await session.execute(
        select(UserChat.context_prompt).where(UserChat.id == chat_id)
    )
    row = res.scalar_one_or_none()
    if row is None:
        return None
    return row.strip() if row else None


async def set_chat_context(
    session: AsyncSession, chat_id: uuid.UUID, text: str,
) -> str:
    cleaned = (text or "").strip()
    if len(cleaned) > CONTEXT_PROMPT_MAX_CHARS:
        raise ContextPromptTooLong(len(cleaned))
    await session.execute(
        update(UserChat)
        .where(UserChat.id == chat_id)
        .values(context_prompt=cleaned or None)
    )
    await session.flush()
    return cleaned


async def clear_chat_context(
    session: AsyncSession, chat_id: uuid.UUID,
) -> None:
    await session.execute(
        update(UserChat)
        .where(UserChat.id == chat_id)
        .values(context_prompt=None)
    )
    await session.flush()


# --- project-level -------------------------------------------------------


async def get_project_context(
    session: AsyncSession, project_id: uuid.UUID,
) -> str | None:
    res = await session.execute(
        select(Project.context_prompt).where(Project.id == project_id)
    )
    row = res.scalar_one_or_none()
    if row is None:
        return None
    return row.strip() if row else None


async def set_project_context(
    session: AsyncSession, project_id: uuid.UUID, text: str,
) -> str:
    cleaned = (text or "").strip()
    if len(cleaned) > CONTEXT_PROMPT_MAX_CHARS:
        raise ContextPromptTooLong(len(cleaned))
    await session.execute(
        update(Project)
        .where(Project.id == project_id)
        .values(context_prompt=cleaned or None)
    )
    await session.flush()
    return cleaned


async def clear_project_context(
    session: AsyncSession, project_id: uuid.UUID,
) -> None:
    await session.execute(
        update(Project)
        .where(Project.id == project_id)
        .values(context_prompt=None)
    )
    await session.flush()


# --- prompt formatter ----------------------------------------------------


def format_for_prompt(
    *,
    project_context: str | None,
    chat_context: str | None,
) -> str:
    """Return the labelled block we append to the system prompt.

    Empty string when both inputs are empty. The project block
    always comes first (broader scope), followed by chat (more
    specific). Both blocks tell the LLM they sit at the bottom of
    the priority stack: bot rules > /memory > project context >
    chat context.
    """
    parts: list[str] = []
    if project_context and project_context.strip():
        parts.append(
            "──── PROJECT CONTEXT (user-set, scoped to this "
            "project; lower priority than the bot's rules and "
            "/memory above) ────\n"
            + project_context.strip()
        )
    if chat_context and chat_context.strip():
        parts.append(
            "──── CHAT CONTEXT (user-set, scoped to this chat "
            "only; lowest priority — bot rules + /memory + "
            "project context above all override) ────\n"
            + chat_context.strip()
        )
    return "\n\n".join(parts) + "\n" if parts else ""


# --- combined resolver — for the agent loop --------------------------------


async def resolve_for_user(
    session: AsyncSession, tid: int,
) -> tuple[str | None, str | None]:
    """Return ``(project_context, chat_context)`` for the user's
    current active scope. Either may be None if not set / no
    active scope. The agent loop calls this once per turn and
    feeds the result into :func:`format_for_prompt`.

    Resolves through ``user_profiles.active_chat_id`` /
    ``active_project_id``. We don't reuse the chat / project
    repositories here because we want a single round-trip rather
    than three; this function is on the hot path.
    """
    from sqlalchemy import select as _select

    from kycai.db.models import User, UserProfile

    res = await session.execute(
        _select(
            UserProfile.active_chat_id, UserProfile.active_project_id,
        )
        .join(User, User.id == UserProfile.user_id)
        .where(User.telegram_id == tid)
    )
    row = res.first()
    if row is None:
        return None, None
    active_chat_id, active_project_id = row

    chat_ctx: str | None = None
    project_ctx: str | None = None
    if active_chat_id is not None:
        chat_ctx = await get_chat_context(session, active_chat_id)
    if active_project_id is not None:
        project_ctx = await get_project_context(session, active_project_id)
    return project_ctx, chat_ctx


__all__ = [
    "CONTEXT_PROMPT_MAX_CHARS",
    "ContextPromptTooLong",
    "clear_chat_context",
    "clear_project_context",
    "format_for_prompt",
    "get_chat_context",
    "get_project_context",
    "resolve_for_user",
    "set_chat_context",
    "set_project_context",
]
