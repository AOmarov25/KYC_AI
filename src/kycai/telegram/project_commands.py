"""``/project`` and ``/projects`` Telegram surface — Phase 17.

A project is a folder of chats. The user's currently-active project
(``user_profiles.active_project_id``) scopes the ``/chats`` listing,
``chat_recall`` searches, and where ``/chat new`` lands new chats.
NULL = "root mode" — only chats with ``project_id IS NULL`` are
visible.

Subcommands:

  ``/projects``               — list projects with chat counts
  ``/project new <name>``     — create + switch into the project
  ``/project <n>``            — switch into project #n
  ``/project leave``          — back to root (no active project)
  ``/project rename <n> <name>``
  ``/project delete <n>``     — soft-delete; chats inside become
                                root chats
  ``/project help``           — usage
"""

from __future__ import annotations

import shlex
from contextlib import suppress
from typing import Any

import structlog
from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from kycai.chat.history import reload_for_active_chat
from kycai.chats.projects import (
    ProjectNotFound,
    ProjectQuotaExceeded,
    ProjectSummary,
    create_project,
    hard_delete_project,
    list_projects,
    merge_projects,
    rename_project,
    soft_delete_project,
    switch_active_project,
)
from kycai.chats.repository import (
    hard_delete_chat,
    list_chats as _list_chats,
)
from kycai.config.plans import get_projects_max
from kycai.db.queries import get_user_plan
from kycai.profile.service import get_or_create_user

log = structlog.get_logger(__name__)


_HELP = (
    "<b>📁 Проекты</b>\n\n"
    "Папка с чатами и изолированной памятью. Внутри проекта "
    "<code>/chats</code> показывает только чаты этого проекта, "
    "а инструмент <code>chat_recall</code> ищет только в них. "
    "Контекст из других проектов не подмешивается.\n\n"
    "<b>Команды:</b>\n"
    "<code>/projects</code> — список проектов\n"
    "<code>/project new &lt;имя&gt;</code> — создать + войти\n"
    "<code>/project &lt;n&gt;</code> — войти в проект n\n"
    "<code>/project leave</code> — выйти в корень\n"
    "<code>/project merge &lt;src&gt; &lt;dst&gt;</code> — "
    "слить проекты (чаты src уезжают в dst, src удаляется)\n"
    "<code>/project rename &lt;n&gt; &lt;имя&gt;</code> — переименовать\n"
    "<code>/project delete &lt;n&gt;</code> — удалить (чаты "
    "внутри станут корневыми)\n"
    "<code>/project purge &lt;n&gt;</code> — стереть безвозвратно "
    "(вместе со всеми чатами и сообщениями внутри)\n"
    "<code>/project help</code> — это сообщение\n\n"
    "В корне (вне проекта) видны только чаты, не привязанные ни "
    "к какому проекту."
)


def _format_project_line(idx: int, p: ProjectSummary) -> str:
    marker = "▶" if p.is_active else "  "
    chats = f"{p.chat_count} {'чат' if p.chat_count == 1 else 'чатов'}"
    return f"{marker} <b>{idx}.</b> <code>{p.name[:80]}</code> · {chats}"


async def _purge_active_temp_chat(session: Any, tid: int) -> bool:
    """Phase 19 — if the user's active chat is temporary, hard-
    delete it before flipping the project context. Returns True
    iff a temp chat was purged so the caller can mention it.
    """
    chats = await _list_chats(session, tid)
    current = next((c for c in chats if c.is_active), None)
    if current is not None and current.is_temporary:
        await hard_delete_chat(session, current.id)
        return True
    return False


def create_project_router() -> Router:
    router = Router(name="project")

    # ── /projects ────────────────────────────────────────────────────

    @router.message(Command("projects"))
    async def cmd_projects(
        message: Message,
        session_factory: Any,
        redis: Any,
    ) -> None:
        tid: int = message.from_user.id  # type: ignore[union-attr]
        async with session_factory() as session:
            await get_or_create_user(session, tid)
            projects = await list_projects(session, tid)
            plan = await get_user_plan(session, redis, tid)
        cap = get_projects_max(plan)
        cap_str = "∞" if cap < 0 else str(cap)

        if not projects:
            await message.answer(
                "📁 Проектов нет. Создай первый — "
                "<code>/project new &lt;имя&gt;</code>.\n"
                "Без проектов чаты живут в корне (видны через "
                "<code>/chats</code>).",
                parse_mode="HTML",
            )
            return

        lines = [
            f"<b>📁 Проекты</b> · {len(projects)}/{cap_str}",
            "",
        ]
        for i, p in enumerate(projects, 1):
            lines.append(_format_project_line(i, p))
        active = next((p for p in projects if p.is_active), None)
        lines.append("")
        if active is not None:
            lines.append(
                f"Сейчас внутри: <b>{active.name[:60]}</b>. "
                "<code>/project leave</code> — выйти."
            )
        else:
            lines.append(
                "Сейчас в корне (вне проекта). "
                "<code>/project &lt;n&gt;</code> — войти."
            )
        await message.answer("\n".join(lines), parse_mode="HTML")

    # ── /project <subcommand> ────────────────────────────────────────

    @router.message(Command("project"))
    async def cmd_project(
        message: Message,
        command: CommandObject,
        session_factory: Any,
        redis: Any,
    ) -> None:
        tid: int = message.from_user.id  # type: ignore[union-attr]
        raw = (command.args or "").strip()
        if not raw:
            await message.answer(_HELP, parse_mode="HTML")
            return
        try:
            argv = shlex.split(raw)
        except ValueError:
            argv = raw.split()
        sub = argv[0].lower()
        rest = argv[1:]

        if sub in ("help", "?", "-h", "--help"):
            await message.answer(_HELP, parse_mode="HTML")
            return

        async with session_factory() as session:
            await get_or_create_user(session, tid)
            plan = await get_user_plan(session, redis, tid)

        if sub == "new":
            if not rest:
                await message.answer(
                    "Использование: <code>/project new &lt;имя&gt;</code>",
                    parse_mode="HTML",
                )
                return
            name = " ".join(rest)
            try:
                async with session_factory() as session:
                    purged_temp = await _purge_active_temp_chat(
                        session, tid,
                    )
                    project = await create_project(
                        session, tid, name=name, plan=plan,
                    )
                    await session.commit()
            except ProjectQuotaExceeded as exc:
                await message.answer(
                    f"📁 Лимит проектов ({exc.used}/{exc.cap}). "
                    "Удали неиспользуемый: "
                    "<code>/project delete &lt;n&gt;</code>.",
                    parse_mode="HTML",
                )
                return
            except ValueError:
                await message.answer("📁 Имя не может быть пустым.")
                return
            await reload_for_active_chat(redis, tid, session_factory)
            tail = "\n\n<i>⏱ Прежний временный чат удалён.</i>" if purged_temp else ""
            await message.answer(
                f"📁 Создан проект <code>{project.name[:80]}</code>, "
                "ты внутри. Любой <code>/chat new</code> теперь "
                f"создаст чат в этом проекте.{tail}",
                parse_mode="HTML",
            )
            return

        if sub in ("leave", "exit", "out"):
            async with session_factory() as session:
                purged_temp = await _purge_active_temp_chat(session, tid)
                prev = await switch_active_project(session, tid, None)
                await session.commit()
            await reload_for_active_chat(redis, tid, session_factory)
            tail = "\n\n<i>⏱ Временный чат удалён.</i>" if purged_temp else ""
            if prev is None:
                await message.answer(
                    f"📁 Ты и так в корне.{tail}",
                    parse_mode="HTML",
                )
            else:
                await message.answer(
                    f"📁 Вышел из проекта "
                    f"<code>{prev.name[:80]}</code>. Ты в корне.{tail}",
                    parse_mode="HTML",
                )
            return

        if sub == "rename":
            if len(rest) < 2:
                await message.answer(
                    "Использование: <code>/project rename &lt;n&gt; "
                    "&lt;имя&gt;</code>",
                    parse_mode="HTML",
                )
                return
            try:
                idx = int(rest[0])
            except ValueError:
                await message.answer("Номер должен быть числом.")
                return
            new_name = " ".join(rest[1:])
            async with session_factory() as session:
                projects = await list_projects(session, tid)
            if idx < 1 or idx > len(projects):
                await message.answer(
                    f"Проекта #{idx} нет — посмотри <code>/projects</code>.",
                    parse_mode="HTML",
                )
                return
            target = projects[idx - 1]
            try:
                async with session_factory() as session:
                    await rename_project(
                        session, tid, target.id, new_name,
                    )
                    await session.commit()
            except ProjectNotFound:
                await message.answer("Проект не найден.")
                return
            except ValueError:
                await message.answer("📁 Имя не может быть пустым.")
                return
            await message.answer(
                f"📁 Переименован: <code>{new_name[:80]}</code>",
                parse_mode="HTML",
            )
            return

        if sub == "merge":
            if len(rest) < 2:
                await message.answer(
                    "Использование: <code>/project merge "
                    "&lt;src&gt; &lt;dst&gt;</code> — сольёт чаты "
                    "из проекта src в dst, сам src удалится.",
                    parse_mode="HTML",
                )
                return
            try:
                src_idx = int(rest[0])
                dst_idx = int(rest[1])
            except ValueError:
                await message.answer("Номера должны быть числами.")
                return
            if src_idx == dst_idx:
                await message.answer(
                    "Источник и цель не могут совпадать.",
                )
                return
            async with session_factory() as session:
                projects = await list_projects(session, tid)
            if (
                src_idx < 1 or src_idx > len(projects)
                or dst_idx < 1 or dst_idx > len(projects)
            ):
                await message.answer(
                    f"Проектов всего {len(projects)} — посмотри "
                    "<code>/projects</code>.",
                    parse_mode="HTML",
                )
                return
            src = projects[src_idx - 1]
            dst = projects[dst_idx - 1]
            try:
                async with session_factory() as session:
                    moved, target_name = await merge_projects(
                        session, tid,
                        source_id=src.id, target_id=dst.id,
                    )
                    await session.commit()
            except (ProjectNotFound, ValueError) as exc:
                await message.answer(f"📁 Сбой: {exc}")
                return
            if src.is_active or dst.is_active:
                await reload_for_active_chat(redis, tid, session_factory)
            await message.answer(
                f"📁 Проект «{src.name[:60]}» влит в "
                f"<b>{target_name[:60]}</b>. Перенесено {moved} "
                f"чатов. Источник удалён.",
                parse_mode="HTML",
            )
            return

        if sub in ("delete", "purge"):
            hard = (sub == "purge")
            if not rest:
                await message.answer(
                    f"Использование: <code>/project {sub} &lt;n&gt;</code>",
                    parse_mode="HTML",
                )
                return
            try:
                idx = int(rest[0])
            except ValueError:
                await message.answer("Номер должен быть числом.")
                return
            async with session_factory() as session:
                projects = await list_projects(session, tid)
            if idx < 1 or idx > len(projects):
                await message.answer(f"Проекта #{idx} нет.")
                return
            target = projects[idx - 1]
            try:
                async with session_factory() as session:
                    if hard:
                        await hard_delete_project(
                            session, tid, target.id,
                        )
                    else:
                        await soft_delete_project(
                            session, tid, target.id,
                        )
                    await session.commit()
            except ProjectNotFound:
                await message.answer("Проект не найден.")
                return
            if target.is_active:
                await reload_for_active_chat(
                    redis, tid, session_factory,
                )
            if hard:
                await message.answer(
                    f"📁 Проект «{target.name[:80]}» <b>стёрт "
                    "безвозвратно</b>. Все его чаты "
                    f"({target.chat_count}) и сообщения удалены.",
                    parse_mode="HTML",
                )
            else:
                await message.answer(
                    f"📁 Проект «{target.name[:80]}» удалён. "
                    f"{target.chat_count} чатов внутри стали "
                    "корневыми — увидишь их в корне через "
                    "<code>/chats</code>.",
                    parse_mode="HTML",
                )
            return

        # Numeric → switch into project #n.
        try:
            idx = int(sub)
        except ValueError:
            await message.answer(
                f"Неизвестная подкоманда: <code>{sub}</code>. "
                "См. <code>/project help</code>.",
                parse_mode="HTML",
            )
            return
        async with session_factory() as session:
            projects = await list_projects(session, tid)
        if idx < 1 or idx > len(projects):
            await message.answer(
                f"Проекта #{idx} нет — посмотри <code>/projects</code>.",
                parse_mode="HTML",
            )
            return
        target = projects[idx - 1]
        if target.is_active:
            await message.answer(
                f"Уже внутри: <code>{target.name[:60]}</code>",
                parse_mode="HTML",
            )
            return
        try:
            async with session_factory() as session:
                purged_temp = await _purge_active_temp_chat(session, tid)
                await switch_active_project(session, tid, target.id)
                await session.commit()
        except ProjectNotFound:
            await message.answer("Проект не найден.")
            return
        await reload_for_active_chat(redis, tid, session_factory)
        tail = "\n\n<i>⏱ Прежний временный чат удалён.</i>" if purged_temp else ""
        await message.answer(
            f"📁 Вошёл в проект <code>{target.name[:80]}</code> "
            f"({target.chat_count} чатов). Контекст и поиск теперь "
            f"ограничены этим проектом.{tail}",
            parse_mode="HTML",
        )

    return router


__all__ = ["create_project_router"]
