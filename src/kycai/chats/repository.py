"""CRUD + recall over per-user chat threads. Phase 16.

One row in ``user_chats`` is one logical conversation. The user's
active chat is pointed to by ``user_profiles.active_chat_id``; turn
history persists into ``chat_messages`` on every assistant turn so
the recall tool can search across the user's whole history.

Public API (kept narrow on purpose — handlers never reach into the
SQLAlchemy session directly for these tables):

* :func:`list_chats` — page through a user's live chats, ordered by
  ``last_used_at`` descending.
* :func:`get_or_create_active` — resolve the active chat,
  provisioning a fresh one when the user has none.
* :func:`create_chat` — quota-checked, returns the new row.
* :func:`switch_active` — flip pointer + return prev chat.
* :func:`rename_chat` — set title.
* :func:`soft_delete_chat` — flag deleted_at; doesn't free FK on
  active_chat (FK is ON DELETE SET NULL).
* :func:`append_message` — persist + bump message_count + roll the
  oldest off the 1000-message tail.
* :func:`load_recent` — last N messages, oldest-first (suitable
  for OpenAI ``messages=[]`` shape).
* :func:`recall_search` — FTS over the active chat + N nearest
  neighbour chats (by ``last_used_at``).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import structlog
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from kycai.config.plans import get_chats_max
from kycai.db.models import ChatMessage, User, UserChat, UserProfile

# Aliased so the ``get_active_chat_flags`` JOIN reads cleanly
# without shadowing the ``UserProfile`` import elsewhere.
_UserProfile_alias = UserProfile

log = structlog.get_logger(__name__)


# Hard storage limits — bumping these doesn't need a migration.
MESSAGES_PER_CHAT: int = 1000
NEIGHBOUR_CHATS_FOR_RECALL: int = 20


# --- exceptions ------------------------------------------------------------


class ChatQuotaExceeded(Exception):
    def __init__(self, used: int, cap: int) -> None:
        super().__init__(f"used {used} of {cap}")
        self.used = used
        self.cap = cap


class ChatNotFound(Exception):
    pass


# --- shapes ----------------------------------------------------------------


@dataclass(frozen=True)
class ChatSummary:
    """Lightweight chat-list row — everything ``/chats`` needs for
    rendering without loading the full message body."""

    id: uuid.UUID
    title: str | None
    summary: str | None
    message_count: int
    last_used_at: datetime
    is_active: bool
    is_temporary: bool = False
    is_isolated: bool = False


@dataclass(frozen=True)
class RecallHit:
    """One match from :func:`recall_search`. Carries enough context
    that the LLM can decide whether the snippet is relevant without
    a follow-up DB call."""

    chat_id: uuid.UUID
    chat_title: str | None
    role: str
    content: str
    created_at: datetime
    is_current_chat: bool


# --- internal helpers ------------------------------------------------------


async def _user_for_tid(session: AsyncSession, tid: int) -> User:
    """Resolve User row by Telegram id; raises if missing (callers
    should have run ``get_or_create_user`` first)."""
    res = await session.execute(
        select(User).where(User.telegram_id == tid)
    )
    user = res.scalar_one_or_none()
    if user is None:
        raise ChatNotFound(f"user tg:{tid} not found")
    return user


async def _profile_for(
    session: AsyncSession, user_id: uuid.UUID,
) -> UserProfile:
    """Return the user's profile, creating an empty row if missing.

    Until 2026-04-26 this returned ``UserProfile | None`` and callers
    guarded with ``if profile is not None`` — but in practice that
    pattern silently swallowed ``profile.active_chat_id = chat.id``
    assignments, so every turn manufactured a fresh chat instead of
    reusing the existing active one. Empty profile creation here is
    cheap (one row, no side effects on other features) and makes the
    chat / project / context_prompt machinery actually persistent.

    Race-safe via ``INSERT ... ON CONFLICT DO NOTHING`` against the
    ``uq_user_profiles_user_id`` constraint.
    """
    res = await session.execute(
        select(UserProfile).where(UserProfile.user_id == user_id)
    )
    profile = res.scalar_one_or_none()
    if profile is not None:
        return profile
    stmt = (
        pg_insert(UserProfile)
        .values(user_id=user_id, display_name="")
        .on_conflict_do_nothing(index_elements=["user_id"])
    )
    await session.execute(stmt)
    await session.flush()
    res = await session.execute(
        select(UserProfile).where(UserProfile.user_id == user_id)
    )
    return res.scalar_one()


async def _live_chat_count(session: AsyncSession, user_id: uuid.UUID) -> int:
    res = await session.execute(
        select(func.count(UserChat.id)).where(
            UserChat.user_id == user_id,
            UserChat.deleted_at.is_(None),
        )
    )
    return int(res.scalar_one() or 0)


# --- CRUD ------------------------------------------------------------------


async def list_chats(
    session: AsyncSession, tid: int,
) -> list[ChatSummary]:
    """List a user's live chats, most-recently-used first.

    Phase 17: scoped to the user's currently-active project. When
    ``user_profiles.active_project_id`` is set the listing only
    contains chats inside that project; when NULL (root mode) it
    only contains chats with ``project_id IS NULL``. This is what
    enforces the "контекст работает только внутри них" property —
    chats from other scopes are simply invisible until the user
    switches projects.
    """
    user = await _user_for_tid(session, tid)
    profile = await _profile_for(session, user.id)
    active_id = profile.active_chat_id if profile else None
    active_project_id = profile.active_project_id if profile else None

    project_filter = (
        UserChat.project_id == active_project_id
        if active_project_id is not None
        else UserChat.project_id.is_(None)
    )

    res = await session.execute(
        select(UserChat)
        .where(
            UserChat.user_id == user.id,
            UserChat.deleted_at.is_(None),
            project_filter,
        )
        .order_by(UserChat.last_used_at.desc())
    )
    rows = list(res.scalars().all())
    return [
        ChatSummary(
            id=c.id,
            title=c.title,
            summary=c.summary,
            message_count=c.message_count,
            last_used_at=c.last_used_at,
            is_active=(active_id == c.id),
            is_temporary=bool(getattr(c, "is_temporary", False)),
            is_isolated=bool(getattr(c, "is_isolated", False)),
        )
        for c in rows
    ]


async def create_chat(
    session: AsyncSession,
    tid: int,
    *,
    plan: str,
    title: str | None = None,
    make_active: bool = True,
    project_id: uuid.UUID | None | object = ...,
    is_temporary: bool = False,
    is_isolated: bool = False,
) -> UserChat:
    """Create a new chat, enforcing per-tier cap. Returns the row.

    Phase 17: by default the new chat inherits the user's currently-
    active project (NULL = root). Pass ``project_id=None`` to force
    a root chat regardless of context, or pass an explicit UUID to
    pin a different project. The sentinel default (``...``) means
    "use the active scope".

    Phase 19: ``is_temporary=True`` flags the chat for hard-delete
    on the next switch. Counted toward the per-tier cap like any
    other chat — temp chats are short-lived but not unlimited.
    """
    user = await _user_for_tid(session, tid)
    cap = get_chats_max(plan)
    used = await _live_chat_count(session, user.id)
    if cap >= 0 and used >= cap:
        raise ChatQuotaExceeded(used=used, cap=cap)

    if project_id is ...:
        profile = await _profile_for(session, user.id)
        project_id = (
            profile.active_project_id if profile else None
        )

    chat = UserChat(
        user_id=user.id,
        title=title.strip()[:120] if title else None,
        project_id=project_id,
        is_temporary=is_temporary,
        is_isolated=is_isolated,
    )
    session.add(chat)
    await session.flush()

    if make_active:
        profile = await _profile_for(session, user.id)
        if profile is not None:
            profile.active_chat_id = chat.id
            await session.flush()

    log.info(
        "chats.created",
        tid=tid, chat_id=str(chat.id),
        title=chat.title or "(untitled)",
    )
    return chat


async def get_or_create_active(
    session: AsyncSession, tid: int, *, plan: str,
) -> UserChat:
    """Return the user's currently-active chat, materialising one
    when there isn't any (first-time interaction). Bumps
    ``last_used_at`` on every call so the chat surfaces at the top
    of ``/chats``."""
    user = await _user_for_tid(session, tid)
    profile = await _profile_for(session, user.id)

    chat: UserChat | None = None
    if profile is not None and profile.active_chat_id is not None:
        res = await session.execute(
            select(UserChat).where(
                UserChat.id == profile.active_chat_id,
                UserChat.deleted_at.is_(None),
            )
        )
        chat = res.scalar_one_or_none()

    if chat is None:
        chat = await create_chat(
            session, tid, plan=plan, title=None, make_active=True,
        )
    else:
        chat.last_used_at = datetime.now(UTC)
        await session.flush()
    return chat


async def switch_active(
    session: AsyncSession, tid: int, target_chat_id: uuid.UUID,
) -> tuple[UserChat | None, UserChat]:
    """Flip the active pointer to *target_chat_id*. Returns
    ``(prev_chat, new_chat)`` so the handler can summarise the
    previous one for the user.

    Raises :class:`ChatNotFound` if the target doesn't exist /
    belongs to another user.
    """
    user = await _user_for_tid(session, tid)
    res = await session.execute(
        select(UserChat).where(
            UserChat.id == target_chat_id,
            UserChat.user_id == user.id,
            UserChat.deleted_at.is_(None),
        )
    )
    target = res.scalar_one_or_none()
    if target is None:
        raise ChatNotFound(str(target_chat_id))

    profile = await _profile_for(session, user.id)
    prev_chat: UserChat | None = None
    if profile is not None and profile.active_chat_id is not None:
        prev_res = await session.execute(
            select(UserChat).where(UserChat.id == profile.active_chat_id)
        )
        prev_chat = prev_res.scalar_one_or_none()

    if profile is not None:
        profile.active_chat_id = target.id
    target.last_used_at = datetime.now(UTC)
    await session.flush()
    return prev_chat, target


async def rename_chat(
    session: AsyncSession, tid: int, chat_id: uuid.UUID, new_title: str,
) -> UserChat:
    user = await _user_for_tid(session, tid)
    res = await session.execute(
        select(UserChat).where(
            UserChat.id == chat_id,
            UserChat.user_id == user.id,
            UserChat.deleted_at.is_(None),
        )
    )
    chat = res.scalar_one_or_none()
    if chat is None:
        raise ChatNotFound(str(chat_id))
    chat.title = new_title.strip()[:120]
    chat.updated_at = datetime.now(UTC)
    await session.flush()
    return chat


async def hard_delete_chat(
    session: AsyncSession, chat_id: uuid.UUID,
) -> None:
    """Phase 19 — irreversible delete used for temp-chat cleanup
    on switch. Cascades through to ``chat_messages`` via the FK.
    Also clears ``user_profiles.active_chat_id`` if it pointed
    here, so the next turn auto-creates a fresh chat in the new
    scope rather than failing on a dangling reference."""
    from kycai.db.models import UserProfile

    # Clear pointers first.
    await session.execute(
        update(UserProfile)
        .where(UserProfile.active_chat_id == chat_id)
        .values(active_chat_id=None)
    )
    # Cascade delete via FK takes chat_messages with us.
    await session.execute(
        delete(UserChat).where(UserChat.id == chat_id)
    )
    await session.flush()
    log.info("chats.hard_deleted", chat_id=str(chat_id))


async def soft_delete_chat(
    session: AsyncSession, tid: int, chat_id: uuid.UUID,
) -> None:
    user = await _user_for_tid(session, tid)
    await session.execute(
        update(UserChat)
        .where(
            UserChat.id == chat_id,
            UserChat.user_id == user.id,
            UserChat.deleted_at.is_(None),
        )
        .values(deleted_at=datetime.now(UTC))
    )
    # active_chat_id FK has ON DELETE SET NULL but we soft-delete,
    # so we have to clear the pointer manually.
    profile = await _profile_for(session, user.id)
    if profile is not None and profile.active_chat_id == chat_id:
        profile.active_chat_id = None
    await session.flush()


# --- message persistence ---------------------------------------------------


async def append_message(
    session: AsyncSession,
    *,
    tid: int,
    chat_id: uuid.UUID,
    role: str,
    content: str,
) -> ChatMessage:
    """Append a turn to the chat. Trims the chat back to
    ``MESSAGES_PER_CHAT`` rows by deleting the oldest if needed."""
    user = await _user_for_tid(session, tid)
    msg = ChatMessage(
        chat_id=chat_id,
        user_id=user.id,
        role=role,
        content=content,
    )
    session.add(msg)
    # Bump count + last_used_at on the parent chat.
    await session.execute(
        update(UserChat)
        .where(UserChat.id == chat_id)
        .values(
            message_count=UserChat.message_count + 1,
            last_used_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
        )
    )
    await session.flush()

    # Trim oldest if over cap. Done as a single delete-by-id-not-in-
    # (latest 1000) query so we don't load N rows just to delete a
    # few. Postgres handles this efficiently with the index on
    # (chat_id, created_at).
    excess = await session.execute(
        select(func.count(ChatMessage.id)).where(
            ChatMessage.chat_id == chat_id
        )
    )
    total = int(excess.scalar_one() or 0)
    if total > MESSAGES_PER_CHAT:
        keep = (
            select(ChatMessage.id)
            .where(ChatMessage.chat_id == chat_id)
            .order_by(ChatMessage.created_at.desc())
            .limit(MESSAGES_PER_CHAT)
            .scalar_subquery()
        )
        await session.execute(
            delete(ChatMessage).where(
                ChatMessage.chat_id == chat_id,
                ChatMessage.id.not_in(keep),
            )
        )
    return msg


async def load_recent(
    session: AsyncSession,
    chat_id: uuid.UUID,
    *,
    limit: int = 50,
) -> list[dict[str, str]]:
    """Return the last *limit* messages oldest-first as
    ``[{"role": ..., "content": ...}, ...]`` — the shape the LLM
    client expects."""
    res = await session.execute(
        select(ChatMessage.role, ChatMessage.content, ChatMessage.created_at)
        .where(ChatMessage.chat_id == chat_id)
        .order_by(ChatMessage.created_at.desc())
        .limit(limit)
    )
    rows = list(res.all())
    rows.reverse()   # back to chronological order
    return [{"role": r.role, "content": r.content} for r in rows]


async def get_active_chat_flags(
    session: AsyncSession, tid: int,
) -> tuple[bool, bool]:
    """Phase 19/20 — fast hot-path read for ``(is_temporary,
    is_isolated)`` of the user's active chat.

    Returns ``(False, False)`` when there's no active chat (e.g.
    first turn before ``get_or_create_active`` has run). The
    agent loop calls this once per turn to decide which prompt
    sources / tools to enable.
    """
    res = await session.execute(
        select(UserChat.is_temporary, UserChat.is_isolated)
        .join(
            _UserProfile_alias,
            _UserProfile_alias.active_chat_id == UserChat.id,
        )
        .join(User, User.id == _UserProfile_alias.user_id)
        .where(User.telegram_id == tid)
    )
    row = res.first()
    if row is None:
        return False, False
    return bool(row[0]), bool(row[1])


async def move_chat(
    session: AsyncSession,
    tid: int,
    chat_id: uuid.UUID,
    *,
    target_project_id: uuid.UUID | None,
) -> UserChat:
    """Phase 22 — move *chat_id* into a different project (or to
    root when ``target_project_id is None``). Returns the
    refreshed row.

    Validation:
      * Chat must belong to *tid*.
      * Target project (when supplied) must also belong to *tid*
        and be live (not soft-deleted).
    """
    user = await _user_for_tid(session, tid)
    res = await session.execute(
        select(UserChat).where(
            UserChat.id == chat_id,
            UserChat.user_id == user.id,
            UserChat.deleted_at.is_(None),
        )
    )
    chat = res.scalar_one_or_none()
    if chat is None:
        raise ChatNotFound(str(chat_id))

    if target_project_id is not None:
        # Defensive — make sure the project belongs to the user.
        from kycai.db.models import Project as _Project

        proj_res = await session.execute(
            select(_Project).where(
                _Project.id == target_project_id,
                _Project.user_id == user.id,
                _Project.deleted_at.is_(None),
            )
        )
        if proj_res.scalar_one_or_none() is None:
            raise ChatNotFound(
                f"target project {target_project_id} not found"
            )

    chat.project_id = target_project_id
    chat.updated_at = datetime.now(UTC)
    await session.flush()
    log.info(
        "chats.moved",
        tid=tid, chat_id=str(chat_id),
        target_project=(
            str(target_project_id) if target_project_id else None
        ),
    )
    return chat


async def set_chat_type(
    session: AsyncSession,
    tid: int,
    chat_id: uuid.UUID,
    *,
    is_temporary: bool,
    is_isolated: bool,
) -> UserChat:
    """Phase 22 — flip the type flags of an existing chat.

    The change "applies from the next message" in the natural
    sense: the agent loop reads ``get_active_chat_flags`` once
    per turn, so the first message sent AFTER this update is the
    first one that runs under the new policy. Existing
    ``chat_messages`` rows are not rewritten — they just sit in
    the chat's history as they were.
    """
    user = await _user_for_tid(session, tid)
    res = await session.execute(
        select(UserChat).where(
            UserChat.id == chat_id,
            UserChat.user_id == user.id,
            UserChat.deleted_at.is_(None),
        )
    )
    chat = res.scalar_one_or_none()
    if chat is None:
        raise ChatNotFound(str(chat_id))
    chat.is_temporary = bool(is_temporary)
    chat.is_isolated = bool(is_isolated)
    chat.updated_at = datetime.now(UTC)
    await session.flush()
    log.info(
        "chats.type_changed",
        tid=tid, chat_id=str(chat_id),
        temporary=chat.is_temporary, isolated=chat.is_isolated,
    )
    return chat


async def update_summary(
    session: AsyncSession, chat_id: uuid.UUID, summary: str,
) -> None:
    await session.execute(
        update(UserChat)
        .where(UserChat.id == chat_id)
        .values(summary=summary[:2000])
    )
    await session.flush()


# --- recall ----------------------------------------------------------------


async def recall_search(
    session: AsyncSession,
    tid: int,
    query: str,
    *,
    max_results: int = 10,
    neighbour_count: int = NEIGHBOUR_CHATS_FOR_RECALL,
) -> list[RecallHit]:
    """Full-text search the user's chat history.

    Searches:
      1. The active chat in full (up to 1000 messages).
      2. Up to *neighbour_count* most-recently-used other chats.

    Ranks by Postgres ``ts_rank`` of ``content`` against
    ``websearch_to_tsquery``. Returns oldest-first within results
    so consecutive snippets read naturally.
    """
    cleaned = (query or "").strip()
    if not cleaned:
        return []
    user = await _user_for_tid(session, tid)
    profile = await _profile_for(session, user.id)
    active_id = profile.active_chat_id if profile else None
    active_project_id = profile.active_project_id if profile else None

    # Phase 17 — scope filter: chats inside the active project (or
    # root chats when there's no active project). Recall NEVER
    # crosses project boundaries — that's the "контекст работает
    # только внутри них" guarantee.
    project_filter = (
        UserChat.project_id == active_project_id
        if active_project_id is not None
        else UserChat.project_id.is_(None)
    )

    # Pick which chats to search. Phase 20: isolated chats are
    # excluded from BOTH directions of recall — they don't leak
    # into other chats' searches, and the active-isolated chat
    # never reaches this code path because the agent loop strips
    # the chat_recall tool entirely. The filter on neighbour_count
    # also drops them just in case the active chat is itself
    # non-isolated but the user has isolated neighbours in the
    # same scope.
    chat_ids: list[uuid.UUID] = []
    if active_id is not None:
        chat_ids.append(active_id)

    res = await session.execute(
        select(UserChat.id)
        .where(
            UserChat.user_id == user.id,
            UserChat.deleted_at.is_(None),
            UserChat.is_isolated.is_(False),
            project_filter,
            UserChat.id != active_id if active_id is not None else text("TRUE"),
        )
        .order_by(UserChat.last_used_at.desc())
        .limit(neighbour_count)
    )
    chat_ids.extend(res.scalars().all())
    if not chat_ids:
        return []

    # FTS query — ``websearch_to_tsquery`` accepts natural input
    # ("foo bar -baz") without us having to escape user-supplied
    # operators.
    sql = text(
        """
        SELECT
            cm.id, cm.chat_id, cm.role, cm.content, cm.created_at,
            uc.title AS chat_title,
            ts_rank(
              to_tsvector('simple', cm.content),
              websearch_to_tsquery('simple', :q)
            ) AS rank
        FROM chat_messages cm
        JOIN user_chats uc ON uc.id = cm.chat_id
        WHERE cm.chat_id = ANY(:chat_ids)
          AND uc.deleted_at IS NULL
          AND uc.is_isolated = FALSE
          AND to_tsvector('simple', cm.content)
              @@ websearch_to_tsquery('simple', :q)
        ORDER BY rank DESC, cm.created_at DESC
        LIMIT :lim
        """
    )
    rows = await session.execute(
        sql,
        {
            "q": cleaned,
            "chat_ids": chat_ids,
            "lim": max_results,
        },
    )
    out: list[RecallHit] = []
    for r in rows:
        out.append(
            RecallHit(
                chat_id=r.chat_id,
                chat_title=r.chat_title,
                role=r.role,
                content=r.content,
                created_at=r.created_at,
                is_current_chat=(r.chat_id == active_id),
            )
        )
    return out


__all__ = [
    "ChatNotFound",
    "ChatQuotaExceeded",
    "ChatSummary",
    "MESSAGES_PER_CHAT",
    "NEIGHBOUR_CHATS_FOR_RECALL",
    "RecallHit",
    "append_message",
    "create_chat",
    "get_active_chat_flags",
    "get_or_create_active",
    "hard_delete_chat",
    "list_chats",
    "load_recent",
    "move_chat",
    "recall_search",
    "rename_chat",
    "set_chat_type",
    "soft_delete_chat",
    "switch_active",
    "update_summary",
]
