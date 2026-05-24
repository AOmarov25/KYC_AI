"""Phase 25 — chat / project sharing.

Three concerns:

1. **One-shot invites** — a creator generates a short
   URL-safe secret bound to either their chat or their project.
   Anyone redeems it once; subsequent attempts on the same secret
   fail with ``InviteAlreadyUsed`` / ``InviteExpired``.
2. **Membership** — once redeemed, the user is added to
   ``chat_members`` (chat scope) or ``project_members`` (project
   scope). Project members reach every chat inside the project,
   including chats added later — that's why we keep two separate
   tables instead of materialising chat membership at redeem time.
3. **Eviction** — owner of the chat/project can kick anyone;
   the user that issued an invite can kick whoever they invited.
   No one else.

Public API:

* :func:`create_invite` — generates secret + DB row.
* :func:`redeem_invite` — single-use, idempotent on already-member.
* :func:`list_members` — ``[(user, invited_by_user_id)]`` for a scope.
* :func:`effective_chat_members` — chat owner + chat members +
  members of the chat's project. Used by the broadcast layer.
* :func:`can_kick` / :func:`kick_member` — permission check + remove.
"""

from __future__ import annotations

import secrets as _secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import structlog
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from kycai.db.models import (
    ChatInvite,
    ChatMember,
    Project,
    ProjectMember,
    User,
    UserChat,
)

log = structlog.get_logger(__name__)


DEFAULT_INVITE_TTL = timedelta(hours=24)


# --- exceptions -----------------------------------------------------------


class InviteError(Exception):
    """Base for invite-related failures."""


class InviteNotFound(InviteError):
    pass


class InviteExpired(InviteError):
    pass


class InviteAlreadyUsed(InviteError):
    pass


class NotPermitted(Exception):
    """User isn't allowed to perform this kick."""


@dataclass(frozen=True)
class InvitedSummary:
    user_id: uuid.UUID
    telegram_id: int | None
    display_name: str
    invited_by_user_id: uuid.UUID | None
    is_owner: bool = False
    via_project: bool = False


# --- internal helpers -----------------------------------------------------


async def _user_for_tid(session: AsyncSession, tid: int) -> User:
    res = await session.execute(
        select(User).where(User.telegram_id == tid)
    )
    user = res.scalar_one_or_none()
    if user is None:
        raise LookupError(f"user tg:{tid} not found")
    return user


async def _user_display(
    session: AsyncSession, user_id: uuid.UUID,
) -> tuple[int | None, str]:
    """Return ``(telegram_id, display_name)`` for the user, falling
    back to ``f"user:{uuid[:8]}"`` when no profile is set."""
    from kycai.db.models import UserProfile

    res = await session.execute(
        select(User.telegram_id, UserProfile.display_name)
        .join(UserProfile, UserProfile.user_id == User.id, isouter=True)
        .where(User.id == user_id)
    )
    row = res.first()
    if row is None:
        return None, f"user:{str(user_id)[:8]}"
    tid, name = row
    return tid, (name or f"user:{str(user_id)[:8]}")


# --- invites --------------------------------------------------------------


async def create_invite(
    session: AsyncSession,
    *,
    creator_tid: int,
    scope: Literal["chat", "project"],
    scope_id: uuid.UUID,
    ttl: timedelta = DEFAULT_INVITE_TTL,
) -> ChatInvite:
    """Mint a one-shot invite. Secret is URL-safe (~16 chars)."""
    user = await _user_for_tid(session, creator_tid)
    # Ownership check — only the owner of the chat/project can
    # create invites for it.
    if scope == "chat":
        res = await session.execute(
            select(UserChat).where(
                UserChat.id == scope_id,
                UserChat.user_id == user.id,
                UserChat.deleted_at.is_(None),
            )
        )
    else:
        res = await session.execute(
            select(Project).where(
                Project.id == scope_id,
                Project.user_id == user.id,
                Project.deleted_at.is_(None),
            )
        )
    if res.scalar_one_or_none() is None:
        raise NotPermitted(
            f"only the owner of {scope}:{scope_id} can invite"
        )
    invite = ChatInvite(
        scope_type=scope,
        scope_id=scope_id,
        secret=_secrets.token_urlsafe(12),
        created_by_user_id=user.id,
        expires_at=datetime.now(UTC) + ttl,
    )
    session.add(invite)
    await session.flush()
    log.info(
        "sharing.invite_created",
        tid=creator_tid, scope=scope, scope_id=str(scope_id),
    )
    return invite


async def redeem_invite(
    session: AsyncSession,
    *,
    redeemer_tid: int,
    secret: str,
) -> tuple[str, uuid.UUID]:
    """One-shot redeem. Adds the user to the right members table.

    Returns ``(scope_type, scope_id)`` so the caller can confirm to
    the user where they just joined.
    """
    user = await _user_for_tid(session, redeemer_tid)
    res = await session.execute(
        select(ChatInvite).where(ChatInvite.secret == secret.strip())
    )
    invite = res.scalar_one_or_none()
    if invite is None:
        raise InviteNotFound(secret)
    if invite.redeemed_at is not None:
        raise InviteAlreadyUsed(secret)
    if (
        invite.expires_at is not None
        and invite.expires_at < datetime.now(UTC)
    ):
        raise InviteExpired(secret)
    if invite.created_by_user_id == user.id:
        raise NotPermitted("can't redeem your own invite")

    # Add membership row. Idempotent — if the user is somehow
    # already a member, we treat the invite as used anyway.
    if invite.scope_type == "chat":
        existing = await session.execute(
            select(ChatMember).where(
                ChatMember.chat_id == invite.scope_id,
                ChatMember.user_id == user.id,
            )
        )
        if existing.scalar_one_or_none() is None:
            session.add(
                ChatMember(
                    chat_id=invite.scope_id,
                    user_id=user.id,
                    invited_by_user_id=invite.created_by_user_id,
                )
            )
    else:
        existing = await session.execute(
            select(ProjectMember).where(
                ProjectMember.project_id == invite.scope_id,
                ProjectMember.user_id == user.id,
            )
        )
        if existing.scalar_one_or_none() is None:
            session.add(
                ProjectMember(
                    project_id=invite.scope_id,
                    user_id=user.id,
                    invited_by_user_id=invite.created_by_user_id,
                )
            )
    invite.redeemed_at = datetime.now(UTC)
    invite.redeemed_by_user_id = user.id
    await session.flush()
    log.info(
        "sharing.invite_redeemed",
        tid=redeemer_tid,
        scope=invite.scope_type,
        scope_id=str(invite.scope_id),
    )
    return invite.scope_type, invite.scope_id


# --- members --------------------------------------------------------------


async def list_chat_members(
    session: AsyncSession, chat_id: uuid.UUID,
) -> list[InvitedSummary]:
    """All people who can SEE the chat: the owner + ``chat_members``
    + ``project_members`` (when the chat lives in a project). The
    ``via_project`` flag distinguishes the two membership paths.
    """
    res = await session.execute(
        select(UserChat.user_id, UserChat.project_id).where(
            UserChat.id == chat_id,
        )
    )
    row = res.first()
    if row is None:
        return []
    owner_id, project_id = row.user_id, row.project_id

    out: list[InvitedSummary] = []

    owner_tid, owner_name = await _user_display(session, owner_id)
    out.append(
        InvitedSummary(
            user_id=owner_id, telegram_id=owner_tid,
            display_name=owner_name, invited_by_user_id=None,
            is_owner=True,
        )
    )

    res = await session.execute(
        select(ChatMember.user_id, ChatMember.invited_by_user_id)
        .where(ChatMember.chat_id == chat_id)
    )
    for r in res.all():
        tid_v, name_v = await _user_display(session, r.user_id)
        out.append(
            InvitedSummary(
                user_id=r.user_id, telegram_id=tid_v,
                display_name=name_v,
                invited_by_user_id=r.invited_by_user_id,
            )
        )

    if project_id is not None:
        res = await session.execute(
            select(
                ProjectMember.user_id, ProjectMember.invited_by_user_id,
            ).where(ProjectMember.project_id == project_id)
        )
        for r in res.all():
            # Skip if already in the per-chat list (owner counts).
            if any(s.user_id == r.user_id for s in out):
                continue
            tid_v, name_v = await _user_display(session, r.user_id)
            out.append(
                InvitedSummary(
                    user_id=r.user_id, telegram_id=tid_v,
                    display_name=name_v,
                    invited_by_user_id=r.invited_by_user_id,
                    via_project=True,
                )
            )
    return out


async def list_project_members(
    session: AsyncSession, project_id: uuid.UUID,
) -> list[InvitedSummary]:
    res = await session.execute(
        select(Project.user_id).where(Project.id == project_id)
    )
    row = res.first()
    if row is None:
        return []
    owner_id = row.user_id
    out: list[InvitedSummary] = []

    owner_tid, owner_name = await _user_display(session, owner_id)
    out.append(
        InvitedSummary(
            user_id=owner_id, telegram_id=owner_tid,
            display_name=owner_name, invited_by_user_id=None,
            is_owner=True,
        )
    )
    res = await session.execute(
        select(
            ProjectMember.user_id, ProjectMember.invited_by_user_id,
        ).where(ProjectMember.project_id == project_id)
    )
    for r in res.all():
        tid_v, name_v = await _user_display(session, r.user_id)
        out.append(
            InvitedSummary(
                user_id=r.user_id, telegram_id=tid_v,
                display_name=name_v,
                invited_by_user_id=r.invited_by_user_id,
            )
        )
    return out


# --- eviction -------------------------------------------------------------


def _can_kick(
    *, kicker_id: uuid.UUID, target: InvitedSummary, scope_owner_id: uuid.UUID,
) -> bool:
    """Owner of the scope can kick anyone except themselves;
    direct inviter can kick their invitee. Per the spec — no
    transitive grandparent rights (apart from owner)."""
    if target.is_owner:
        return False    # nobody can kick the owner
    if scope_owner_id == kicker_id:
        return True     # owner kicks anyone
    return target.invited_by_user_id == kicker_id


async def kick_chat_member(
    session: AsyncSession,
    *,
    kicker_tid: int,
    chat_id: uuid.UUID,
    target_user_id: uuid.UUID,
) -> InvitedSummary:
    """Remove a chat member. Raises :class:`NotPermitted` when the
    caller doesn't have rights, or :class:`LookupError` when the
    target isn't actually a member.
    """
    kicker = await _user_for_tid(session, kicker_tid)
    res = await session.execute(
        select(UserChat.user_id).where(UserChat.id == chat_id)
    )
    row = res.first()
    if row is None:
        raise LookupError(f"chat {chat_id} not found")
    owner_id = row[0]

    members = await list_chat_members(session, chat_id)
    target = next(
        (m for m in members if m.user_id == target_user_id), None,
    )
    if target is None:
        raise LookupError(f"{target_user_id} is not a member of {chat_id}")
    if not _can_kick(
        kicker_id=kicker.id, target=target, scope_owner_id=owner_id,
    ):
        raise NotPermitted("not allowed to kick this member")
    if target.via_project:
        raise NotPermitted(
            "this user joined via project membership; "
            "kick them from the project instead"
        )
    await session.execute(
        delete(ChatMember).where(
            ChatMember.chat_id == chat_id,
            ChatMember.user_id == target_user_id,
        )
    )
    await session.flush()
    log.info(
        "sharing.chat_kick",
        kicker_tid=kicker_tid, chat_id=str(chat_id),
        target=str(target_user_id),
    )
    return target


async def kick_project_member(
    session: AsyncSession,
    *,
    kicker_tid: int,
    project_id: uuid.UUID,
    target_user_id: uuid.UUID,
) -> InvitedSummary:
    kicker = await _user_for_tid(session, kicker_tid)
    res = await session.execute(
        select(Project.user_id).where(Project.id == project_id)
    )
    row = res.first()
    if row is None:
        raise LookupError(f"project {project_id} not found")
    owner_id = row[0]
    members = await list_project_members(session, project_id)
    target = next(
        (m for m in members if m.user_id == target_user_id), None,
    )
    if target is None:
        raise LookupError(
            f"{target_user_id} is not a member of {project_id}"
        )
    if not _can_kick(
        kicker_id=kicker.id, target=target, scope_owner_id=owner_id,
    ):
        raise NotPermitted("not allowed to kick this member")
    await session.execute(
        delete(ProjectMember).where(
            ProjectMember.project_id == project_id,
            ProjectMember.user_id == target_user_id,
        )
    )
    await session.flush()
    log.info(
        "sharing.project_kick",
        kicker_tid=kicker_tid, project_id=str(project_id),
        target=str(target_user_id),
    )
    return target


__all__ = [
    "DEFAULT_INVITE_TTL",
    "InviteAlreadyUsed",
    "InviteError",
    "InviteExpired",
    "InviteNotFound",
    "InvitedSummary",
    "NotPermitted",
    "create_invite",
    "kick_chat_member",
    "kick_project_member",
    "list_chat_members",
    "list_project_members",
    "redeem_invite",
]
