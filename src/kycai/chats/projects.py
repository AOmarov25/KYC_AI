"""Projects = folders containing chats. Phase 17.

Repository sits alongside :mod:`kycai.chats.repository`; the two
share the User / UserProfile lookup helpers but the project layer
is intentionally narrow — its only responsibilities are CRUD on
``projects`` rows and flipping ``user_profiles.active_project_id``.
The chat repository's filters consult that pointer to scope its
own queries.

Public API:

* :func:`list_projects` — live projects for a user, newest first.
* :func:`create_project` — quota-checked.
* :func:`switch_active_project` — flip pointer; pass ``None`` to
  leave (back to root). Returns the prev row.
* :func:`rename_project` / :func:`soft_delete_project`.
* :func:`get_active_project_id` — convenience read for the chat
  repo's filter logic.

A soft-delete on a project flips ``deleted_at`` AND clears
``user_profiles.active_project_id`` if that was the active one.
The chat rows inside don't get cascaded-deleted — the FK is
``ON DELETE SET NULL`` so child chats become root chats and the
user can still reach them via ``/chats`` from root mode.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import structlog
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from kycai.config.plans import get_projects_max
from kycai.db.models import Project, User, UserChat, UserProfile

log = structlog.get_logger(__name__)


class ProjectQuotaExceeded(Exception):
    def __init__(self, used: int, cap: int) -> None:
        super().__init__(f"used {used} of {cap}")
        self.used = used
        self.cap = cap


class ProjectNotFound(Exception):
    pass


@dataclass(frozen=True)
class ProjectSummary:
    """Lightweight row for the ``/projects`` listing."""

    id: uuid.UUID
    name: str
    chat_count: int
    is_active: bool
    created_at: datetime


# --- internal helpers ------------------------------------------------------


async def _user_for_tid(session: AsyncSession, tid: int) -> User:
    res = await session.execute(
        select(User).where(User.telegram_id == tid)
    )
    user = res.scalar_one_or_none()
    if user is None:
        raise ProjectNotFound(f"user tg:{tid} not found")
    return user


async def _profile_for(
    session: AsyncSession, user_id: uuid.UUID,
) -> UserProfile | None:
    res = await session.execute(
        select(UserProfile).where(UserProfile.user_id == user_id)
    )
    return res.scalar_one_or_none()


async def _live_project_count(
    session: AsyncSession, user_id: uuid.UUID,
) -> int:
    res = await session.execute(
        select(func.count(Project.id)).where(
            Project.user_id == user_id,
            Project.deleted_at.is_(None),
        )
    )
    return int(res.scalar_one() or 0)


# --- CRUD ------------------------------------------------------------------


async def list_projects(
    session: AsyncSession, tid: int,
) -> list[ProjectSummary]:
    """List a user's live projects, most recently created first.
    Each row carries the chat count for ``/projects`` rendering."""
    user = await _user_for_tid(session, tid)
    profile = await _profile_for(session, user.id)
    active_id = profile.active_project_id if profile else None

    res = await session.execute(
        select(
            Project.id,
            Project.name,
            Project.created_at,
            func.count(UserChat.id).label("chat_count"),
        )
        .outerjoin(
            UserChat,
            (UserChat.project_id == Project.id)
            & (UserChat.deleted_at.is_(None)),
        )
        .where(
            Project.user_id == user.id,
            Project.deleted_at.is_(None),
        )
        .group_by(Project.id)
        .order_by(Project.created_at.desc())
    )
    return [
        ProjectSummary(
            id=row.id,
            name=row.name,
            chat_count=int(row.chat_count or 0),
            is_active=(row.id == active_id),
            created_at=row.created_at,
        )
        for row in res.all()
    ]


async def create_project(
    session: AsyncSession,
    tid: int,
    *,
    name: str,
    plan: str,
    make_active: bool = True,
) -> Project:
    user = await _user_for_tid(session, tid)
    cleaned = (name or "").strip()
    if not cleaned:
        raise ValueError("project name required")
    cap = get_projects_max(plan)
    used = await _live_project_count(session, user.id)
    if cap >= 0 and used >= cap:
        raise ProjectQuotaExceeded(used=used, cap=cap)

    project = Project(user_id=user.id, name=cleaned[:120])
    session.add(project)
    await session.flush()

    if make_active:
        profile = await _profile_for(session, user.id)
        if profile is not None:
            profile.active_project_id = project.id
            await session.flush()

    log.info(
        "projects.created",
        tid=tid, project_id=str(project.id), name=project.name,
    )
    return project


async def switch_active_project(
    session: AsyncSession, tid: int, target: uuid.UUID | None,
) -> Project | None:
    """Flip the active pointer. Pass *target=None* to leave the
    current project (back to root). Returns the previously active
    project if any."""
    user = await _user_for_tid(session, tid)
    profile = await _profile_for(session, user.id)

    prev: Project | None = None
    if profile is not None and profile.active_project_id is not None:
        res = await session.execute(
            select(Project).where(Project.id == profile.active_project_id)
        )
        prev = res.scalar_one_or_none()

    if target is not None:
        res = await session.execute(
            select(Project).where(
                Project.id == target,
                Project.user_id == user.id,
                Project.deleted_at.is_(None),
            )
        )
        new = res.scalar_one_or_none()
        if new is None:
            raise ProjectNotFound(str(target))
        if profile is not None:
            profile.active_project_id = new.id
    else:
        if profile is not None:
            profile.active_project_id = None

    # Whether we entered or left a project, the active CHAT pointer
    # is no longer meaningful (it's likely a chat from a different
    # scope). Clear it so the next turn auto-creates a fresh chat
    # in the new scope.
    if profile is not None:
        profile.active_chat_id = None
    await session.flush()
    return prev


async def rename_project(
    session: AsyncSession, tid: int, project_id: uuid.UUID, new_name: str,
) -> Project:
    user = await _user_for_tid(session, tid)
    res = await session.execute(
        select(Project).where(
            Project.id == project_id,
            Project.user_id == user.id,
            Project.deleted_at.is_(None),
        )
    )
    project = res.scalar_one_or_none()
    if project is None:
        raise ProjectNotFound(str(project_id))
    cleaned = (new_name or "").strip()[:120]
    if not cleaned:
        raise ValueError("name cannot be empty")
    project.name = cleaned
    project.updated_at = datetime.now(UTC)
    await session.flush()
    return project


async def merge_projects(
    session: AsyncSession,
    tid: int,
    *,
    source_id: uuid.UUID,
    target_id: uuid.UUID,
) -> tuple[int, str]:
    """Phase 22 — fold every chat from *source* into *target*, then
    hard-delete the source project. Returns
    ``(moved_chat_count, target_name)`` so the handler can render
    a human-readable confirmation.

    Both projects must belong to *tid*. Source's
    ``context_prompt`` is appended to target's (as a separator
    block) when present — losing it on merge would surprise
    users who relied on the source's prompt.

    If the user's ``active_project_id`` was the source, it gets
    repointed to the target so they don't end up in a dangling
    scope.
    """
    if source_id == target_id:
        raise ValueError("merge source and target must differ")

    user = await _user_for_tid(session, tid)
    res = await session.execute(
        select(Project).where(
            Project.id.in_([source_id, target_id]),
            Project.user_id == user.id,
            Project.deleted_at.is_(None),
        )
    )
    rows = list(res.scalars().all())
    if len(rows) != 2:
        raise ProjectNotFound("source or target not found / not yours")
    by_id = {p.id: p for p in rows}
    src = by_id[source_id]
    dst = by_id[target_id]

    # Move chats: just flip project_id (cheap UPDATE, no row copy).
    res = await session.execute(
        update(UserChat)
        .where(UserChat.project_id == source_id)
        .values(project_id=target_id)
    )
    moved_count = int(res.rowcount or 0)

    # Carry source context_prompt across — append rather than
    # overwrite so the target's prompt isn't lost.
    if src.context_prompt and src.context_prompt.strip():
        existing = (dst.context_prompt or "").strip()
        appended = (
            f"{existing}\n\n[from merged «{src.name[:40]}»]\n"
            f"{src.context_prompt.strip()}"
            if existing
            else src.context_prompt.strip()
        )
        dst.context_prompt = appended[:4000]   # honour same cap

    # Update the user's active_project_id if it pointed at the source.
    profile = await _profile_for(session, user.id)
    if profile is not None and profile.active_project_id == source_id:
        profile.active_project_id = target_id

    dst.updated_at = datetime.now(UTC)

    # Drop the source project. ``hard_delete_project`` would also
    # nuke any chats still attached, but we just moved them off so
    # this is now an empty-project hard-delete.
    from sqlalchemy import delete as _delete

    await session.execute(
        _delete(Project).where(Project.id == source_id)
    )
    await session.flush()
    log.info(
        "projects.merged",
        tid=tid, source=str(source_id), target=str(target_id),
        moved=moved_count,
    )
    return moved_count, dst.name


async def hard_delete_project(
    session: AsyncSession, tid: int, project_id: uuid.UUID,
) -> None:
    """Phase 21 — irreversible project delete. Hard-removes the
    project row AND every chat that lived inside it (cascade via
    the CASCADE on user_chats.user_id is not enough — we also
    need to hard-delete chats that reference this project).

    Soft-delete leaves chats as root-chats; ``hard_delete_project``
    purges them entirely. ``user_profiles.active_project_id`` is
    cleared by the FK ON DELETE SET NULL on hard delete.
    """
    from sqlalchemy import delete as _delete

    user = await _user_for_tid(session, tid)
    # Find the project (must belong to this user).
    res = await session.execute(
        select(Project).where(
            Project.id == project_id,
            Project.user_id == user.id,
        )
    )
    project = res.scalar_one_or_none()
    if project is None:
        raise ProjectNotFound(str(project_id))

    # Clear active_chat_id pointers for any chat in this project.
    profile = await _profile_for(session, user.id)
    if profile is not None and profile.active_chat_id is not None:
        # If the active chat is in this project, null the pointer.
        res = await session.execute(
            select(UserChat.id).where(
                UserChat.id == profile.active_chat_id,
                UserChat.project_id == project_id,
            )
        )
        if res.scalar_one_or_none() is not None:
            profile.active_chat_id = None
    if profile is not None and profile.active_project_id == project_id:
        profile.active_project_id = None

    # Cascade: delete chats inside (chat_messages cascade via FK).
    await session.execute(
        _delete(UserChat).where(UserChat.project_id == project_id)
    )
    await session.execute(
        _delete(Project).where(Project.id == project_id)
    )
    await session.flush()
    log.info(
        "projects.hard_deleted", tid=tid, project_id=str(project_id),
    )


async def soft_delete_project(
    session: AsyncSession, tid: int, project_id: uuid.UUID,
) -> None:
    user = await _user_for_tid(session, tid)
    await session.execute(
        update(Project)
        .where(
            Project.id == project_id,
            Project.user_id == user.id,
            Project.deleted_at.is_(None),
        )
        .values(deleted_at=datetime.now(UTC))
    )
    # Chats inside the project lose their project_id (FK ON DELETE
    # SET NULL would only fire on a hard delete, so we mirror it
    # explicitly for the soft path).
    await session.execute(
        update(UserChat)
        .where(UserChat.project_id == project_id)
        .values(project_id=None)
    )
    profile = await _profile_for(session, user.id)
    if profile is not None and profile.active_project_id == project_id:
        profile.active_project_id = None
        profile.active_chat_id = None   # see switch_active_project
    await session.flush()


async def get_active_project_id(
    session: AsyncSession, tid: int,
) -> uuid.UUID | None:
    """Convenience read for callers that need the scope filter
    (e.g. the chat repository) without hauling in the full profile
    row."""
    user = await _user_for_tid(session, tid)
    profile = await _profile_for(session, user.id)
    return profile.active_project_id if profile else None


__all__ = [
    "ProjectNotFound",
    "ProjectQuotaExceeded",
    "ProjectSummary",
    "create_project",
    "get_active_project_id",
    "hard_delete_project",
    "list_projects",
    "merge_projects",
    "rename_project",
    "soft_delete_project",
    "switch_active_project",
]
