"""``/chat`` and ``/chats`` Telegram surface — Phase 16.

Subcommands:

  ``/chats``                  — list chats (active marker, msg count)
  ``/chat new``               — create + switch to a fresh chat
  ``/chat <n>``               — switch to chat #n from the list
  ``/chat rename <n> <title>``— rename
  ``/chat delete <n>``        — soft-delete (active pointer cleared)
  ``/chat help``              — usage

Switching summarises the previous chat (if it had messages) and
clears the Redis hot-cache so the next turn lands in a fresh
context.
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
from kycai.chats import llm_helpers
from kycai.chats.repository import (
    ChatNotFound,
    ChatQuotaExceeded,
    ChatSummary,
    create_chat,
    list_chats,
    load_recent,
    rename_chat,
    soft_delete_chat,
    switch_active,
    update_summary,
)
from kycai.config.plans import get_chats_max
from kycai.db.queries import get_user_plan
from kycai.llm.tenancy import get_user_key
from kycai.profile.service import get_or_create_user

log = structlog.get_logger(__name__)


_HELP = (
    "<b>💬 Чаты</b>\n\n"
    "Можно держать несколько отдельных диалогов с разной памятью. "
    "При переключении старый диалог получает короткую выжимку, а "
    "новый стартует с чистого листа. ИИ всё равно может найти "
    "вещи из других чатов через инструмент <code>chat_recall</code>.\n\n"
    "<b>Команды:</b>\n"
    "<code>/chats</code> — список чатов\n"
    "<code>/chat new [название]</code> — создать новый и переключиться\n"
    "<code>/chat temp [название]</code> — ⏱ временный чат "
    "(удалится при следующем переключении)\n"
    "<code>/chat isolated [название]</code> — 🔒 изолированный "
    "чат (только системный промпт, без личных данных)\n"
    "<code>/chat tempiso [название]</code> — 🔒⏱ временный + "
    "изолированный (комбо)\n"
    "<code>/chat &lt;n&gt;</code> — переключиться на чат n из списка\n"
    "<code>/chat move &lt;n&gt; &lt;project_n|root&gt;</code> — "
    "переместить чат в другой проект (или в корень)\n"
    "<code>/chat type &lt;n&gt; "
    "normal|temp|iso|tempiso</code> — сменить тип чата (применится "
    "со следующего сообщения)\n"
    "<code>/chat rename &lt;n&gt; &lt;название&gt;</code> — переименовать\n"
    "<code>/chat delete &lt;n&gt;</code> — удалить (soft-delete)\n"
    "<code>/chat purge &lt;n&gt;</code> — стереть безвозвратно "
    "(вместе со всеми сообщениями)\n"
    "<code>/chat help</code> — это сообщение\n\n"
    "После 2-3 сообщений я сам подберу название. Лимит чатов "
    "зависит от тарифа.\n\n"
    "<b>⏱ Временные чаты:</b> внутри них я не пишу автоматически "
    "ни в /memory, ни в vault, ни в cloud. Только если попросишь "
    "явно («сохрани в vault», «положи в облако»).\n\n"
    "<b>🔒 Изолированные чаты:</b> работает только мой системный "
    "промпт. Я не вижу /memory, vault, cloud, context prompt, "
    "соседних чатов. Сохраняются между переключениями. Полезно "
    "для тестирования/чистых задач без подмешивания твоего "
    "контекста."
)


def _format_chat_line(idx: int, c: ChatSummary) -> str:
    marker = "▶" if c.is_active else "  "
    title = c.title or "(без названия)"
    age = c.last_used_at.strftime("%Y-%m-%d %H:%M")
    flags = ""
    if c.is_isolated:
        flags += " 🔒"
    if c.is_temporary:
        flags += " ⏱"
    return (
        f"{marker} <b>{idx}.</b> <code>{title[:80]}</code>{flags} · "
        f"{c.message_count} сооб · {age}"
    )


async def _resolve_runtime(
    tid: int, session_factory: Any, redis: Any,
) -> tuple[str, str | None, str]:
    """Return (user_tag, api_key, plan)."""
    api_key: str | None = None
    plan = "free"
    try:
        async with session_factory() as session:
            user = await get_or_create_user(session, tid)
            api_key = await get_user_key(user)
            plan = await get_user_plan(session, redis, tid)
    except Exception as exc:  # noqa: BLE001
        log.warning("chat_commands.tenancy_failed", tid=tid, error=str(exc))
    return f"tg:{tid}", api_key, plan


def create_chat_router() -> Router:
    router = Router(name="chat")

    # ── /chats ────────────────────────────────────────────────────────

    @router.message(Command("chats"))
    async def cmd_chats(
        message: Message,
        session_factory: Any,
        redis: Any,
    ) -> None:
        tid: int = message.from_user.id  # type: ignore[union-attr]
        from kycai.chats.projects import get_active_project_id
        from kycai.db.models import Project
        from sqlalchemy import select as _select

        async with session_factory() as session:
            await get_or_create_user(session, tid)
            chats = await list_chats(session, tid)
            plan = await get_user_plan(session, redis, tid)
            project_id = await get_active_project_id(session, tid)
            project_name: str | None = None
            if project_id is not None:
                res = await session.execute(
                    _select(Project.name).where(Project.id == project_id)
                )
                project_name = res.scalar_one_or_none()
        cap = get_chats_max(plan)
        cap_str = "∞" if cap < 0 else str(cap)

        scope_line = (
            f"📁 <b>{project_name[:60]}</b>"
            if project_name
            else "🌳 <i>корень</i> (вне проекта)"
        )

        if not chats:
            await message.answer(
                f"{scope_line}\n\n"
                "💬 В этом скоупе чатов нет. Напиши что-нибудь — "
                "первый чат создастся автоматически.",
                parse_mode="HTML",
            )
            return
        lines = [
            f"{scope_line}",
            f"<b>💬 Чаты</b> · {len(chats)}/{cap_str}",
            "",
        ]
        for i, c in enumerate(chats, 1):
            lines.append(_format_chat_line(i, c))
        lines.append("")
        lines.append(
            "<code>/chat &lt;n&gt;</code> — переключиться · "
            "<code>/chat new</code> · "
            "<code>/chat help</code>"
        )
        await message.answer("\n".join(lines), parse_mode="HTML")

    # ── /chat <subcommand> ────────────────────────────────────────────

    @router.message(Command("chat"))
    async def cmd_chat(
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
        if not argv:
            await message.answer(_HELP, parse_mode="HTML")
            return

        sub = argv[0].lower()
        rest = argv[1:]

        if sub in ("help", "?", "-h", "--help"):
            await message.answer(_HELP, parse_mode="HTML")
            return

        user_tag, api_key, plan = await _resolve_runtime(
            tid, session_factory, redis
        )

        if sub in (
            "new", "temp", "isolated", "iso", "tempiso", "isotemp",
        ):
            is_combo = sub in ("tempiso", "isotemp")
            is_temp = (sub == "temp") or is_combo
            is_iso = (sub in ("isolated", "iso")) or is_combo
            try:
                from kycai.chats.repository import hard_delete_chat

                async with session_factory() as session:
                    # If the active chat is temp, purge it before
                    # the new one is created (otherwise
                    # ChatQuotaExceeded would fire prematurely on
                    # users at the cap).
                    cur_chats = await list_chats(session, tid)
                    current = next(
                        (c for c in cur_chats if c.is_active), None,
                    )
                    purged_temp = False
                    if current is not None and current.is_temporary:
                        await hard_delete_chat(session, current.id)
                        purged_temp = True

                    chat = await create_chat(
                        session, tid, plan=plan,
                        title=" ".join(rest) if rest else None,
                        is_temporary=is_temp,
                        is_isolated=is_iso,
                    )
                    await session.commit()
            except ChatQuotaExceeded as exc:
                await message.answer(
                    f"💬 Лимит чатов исчерпан "
                    f"({exc.used} / {exc.cap}). Удали старый "
                    "<code>/chat delete &lt;n&gt;</code>.",
                    parse_mode="HTML",
                )
                return
            await reload_for_active_chat(redis, tid, session_factory)
            title = chat.title or "(без названия)"
            if is_iso and is_temp:
                marker = "🔒⏱"
                kind = "<b>временный изолированный</b> "
            elif is_iso:
                marker = "🔒"
                kind = "<b>изолированный</b> "
            elif is_temp:
                marker = "⏱"
                kind = "<b>временный</b> "
            else:
                marker = "💬"
                kind = ""
            tail = ""
            if is_iso and is_temp:
                tail = (
                    "\n\n<i>🔒⏱ Временный + изолированный — "
                    "удалится при переключении и работает только "
                    "с системным промптом (без /memory, vault, "
                    "cloud, context-prompt, соседних чатов).</i>"
                )
            elif is_iso:
                tail = (
                    "\n\n<i>🔒 Изолированный — работает только "
                    "системный промпт. Не вижу /memory, vault, "
                    "cloud, context-prompt, соседние чаты. "
                    "Чистый лист.</i>"
                )
            elif is_temp:
                tail = (
                    "\n\n<i>⏱ Временный — удалится при следующем "
                    "переключении. Я не буду автоматически писать "
                    "в /memory, vault или cloud — только если "
                    "явно попросишь.</i>"
                )
            elif purged_temp:
                tail = "\n\n<i>⏱ Прежний временный чат удалён.</i>"
            await message.answer(
                f"{marker} Создан и активирован {kind}чат "
                f"<code>{title}</code>.{tail}",
                parse_mode="HTML",
            )
            return

        if sub == "move":
            from kycai.chats.projects import list_projects
            from kycai.chats.repository import (
                ChatNotFound as _CNF,
                move_chat,
            )

            if len(rest) < 2:
                await message.answer(
                    "Использование: <code>/chat move &lt;n&gt; "
                    "&lt;project_n|root&gt;</code>",
                    parse_mode="HTML",
                )
                return
            try:
                idx = int(rest[0])
            except ValueError:
                await message.answer("Номер чата должен быть числом.")
                return
            target_token = rest[1].lower()
            async with session_factory() as session:
                chats = await list_chats(session, tid)
                projects = await list_projects(session, tid)
            if idx < 1 or idx > len(chats):
                await message.answer(
                    f"Чата #{idx} нет — <code>/chats</code>.",
                    parse_mode="HTML",
                )
                return
            target_project_id: Any = None
            target_label = "🌳 root"
            if target_token in ("root", "0", "none"):
                target_project_id = None
            else:
                try:
                    p_idx = int(target_token)
                except ValueError:
                    await message.answer(
                        "Цель должна быть номером проекта или "
                        "<code>root</code>.",
                        parse_mode="HTML",
                    )
                    return
                if p_idx < 1 or p_idx > len(projects):
                    await message.answer(
                        f"Проекта #{p_idx} нет — "
                        "<code>/projects</code>.",
                        parse_mode="HTML",
                    )
                    return
                target_project_id = projects[p_idx - 1].id
                target_label = f"📁 {projects[p_idx - 1].name[:40]}"
            target = chats[idx - 1]
            try:
                async with session_factory() as session:
                    await move_chat(
                        session, tid, target.id,
                        target_project_id=target_project_id,
                    )
                    await session.commit()
            except _CNF as exc:
                await message.answer(f"💬 Не получилось: {exc}")
                return
            if target.is_active:
                await reload_for_active_chat(redis, tid, session_factory)
            await message.answer(
                f"💬 Чат «{target.title or '(без названия)'}» "
                f"перемещён в {target_label}.",
                parse_mode="HTML",
            )
            return

        if sub == "type":
            from kycai.chats.repository import (
                ChatNotFound as _CNF2,
                set_chat_type,
            )

            if len(rest) < 2:
                await message.answer(
                    "Использование: <code>/chat type &lt;n&gt; "
                    "&lt;normal|temp|iso|tempiso&gt;</code>",
                    parse_mode="HTML",
                )
                return
            try:
                idx = int(rest[0])
            except ValueError:
                await message.answer("Номер чата должен быть числом.")
                return
            kind = rest[1].lower()
            type_map = {
                "normal": (False, False),
                "temp": (True, False),
                "iso": (False, True),
                "isolated": (False, True),
                "tempiso": (True, True),
                "isotemp": (True, True),
            }
            if kind not in type_map:
                await message.answer(
                    "Тип должен быть один из: "
                    "<code>normal</code>, <code>temp</code>, "
                    "<code>iso</code>, <code>tempiso</code>.",
                    parse_mode="HTML",
                )
                return
            new_temp, new_iso = type_map[kind]
            async with session_factory() as session:
                chats = await list_chats(session, tid)
            if idx < 1 or idx > len(chats):
                await message.answer(
                    f"Чата #{idx} нет — <code>/chats</code>.",
                    parse_mode="HTML",
                )
                return
            target = chats[idx - 1]
            try:
                async with session_factory() as session:
                    await set_chat_type(
                        session, tid, target.id,
                        is_temporary=new_temp,
                        is_isolated=new_iso,
                    )
                    await session.commit()
            except _CNF2:
                await message.answer("Чат не найден.")
                return
            marker = (
                "🔒⏱" if (new_temp and new_iso)
                else "🔒" if new_iso
                else "⏱" if new_temp
                else "💬"
            )
            await message.answer(
                f"{marker} Тип чата «{target.title or '(без названия)'}»"
                f" — теперь <b>{kind}</b>. Применится со следующего "
                "сообщения.",
                parse_mode="HTML",
            )
            return

        if sub == "rename":
            if len(rest) < 2:
                await message.answer(
                    "Использование: <code>/chat rename &lt;n&gt; "
                    "&lt;название&gt;</code>",
                    parse_mode="HTML",
                )
                return
            try:
                idx = int(rest[0])
            except ValueError:
                await message.answer("Номер чата должен быть числом.")
                return
            new_title = " ".join(rest[1:])
            async with session_factory() as session:
                chats = await list_chats(session, tid)
            if idx < 1 or idx > len(chats):
                await message.answer(
                    f"Чата #{idx} нет — посмотри <code>/chats</code>.",
                    parse_mode="HTML",
                )
                return
            target = chats[idx - 1]
            try:
                async with session_factory() as session:
                    await rename_chat(session, tid, target.id, new_title)
                    await session.commit()
            except ChatNotFound:
                await message.answer("Чат не найден.")
                return
            await message.answer(
                f"💬 Переименован: <code>{new_title[:80]}</code>",
                parse_mode="HTML",
            )
            return

        if sub in ("delete", "purge"):
            hard = (sub == "purge")
            if not rest:
                await message.answer(
                    f"Использование: <code>/chat {sub} &lt;n&gt;</code>",
                    parse_mode="HTML",
                )
                return
            try:
                idx = int(rest[0])
            except ValueError:
                await message.answer("Номер чата должен быть числом.")
                return
            async with session_factory() as session:
                chats = await list_chats(session, tid)
            if idx < 1 or idx > len(chats):
                await message.answer(
                    f"Чата #{idx} нет.",
                )
                return
            target = chats[idx - 1]
            async with session_factory() as session:
                if hard:
                    from kycai.chats.repository import hard_delete_chat

                    await hard_delete_chat(session, target.id)
                else:
                    await soft_delete_chat(session, tid, target.id)
                await session.commit()
            if target.is_active:
                # Active pointer was cleared inside the delete call;
                # reload Redis cache so the next turn auto-creates
                # a fresh chat in the new scope.
                await reload_for_active_chat(
                    redis, tid, session_factory,
                )
            verb = "стёрт безвозвратно" if hard else "удалён"
            await message.answer(
                f"💬 Чат «{target.title or '(без названия)'}» {verb}.",
            )
            return

        # Numeric → switch to chat #n.
        try:
            idx = int(sub)
        except ValueError:
            await message.answer(
                f"Неизвестная подкоманда: <code>{sub}</code>. "
                "См. <code>/chat help</code>.",
                parse_mode="HTML",
            )
            return

        async with session_factory() as session:
            chats = await list_chats(session, tid)
        if idx < 1 or idx > len(chats):
            await message.answer(
                f"Чата #{idx} нет — посмотри <code>/chats</code>.",
                parse_mode="HTML",
            )
            return
        target = chats[idx - 1]
        if target.is_active:
            await message.answer(
                f"Уже на этом чате: <code>{target.title or '(без названия)'}</code>",
                parse_mode="HTML",
            )
            return

        # Summarise the OUTGOING chat first (background — but we want
        # to display the digest in this same response so synchronous).
        # Skip both the summary AND the persistence for temp chats:
        # they're about to be hard-deleted, and a synthesise call would
        # waste tokens on data that's vanishing.
        prev_summary = ""
        prev_was_temp = False
        prev_id_to_purge: Any = None
        try:
            from kycai.chats.repository import hard_delete_chat

            async with session_factory() as session:
                # Find current active.
                cur_chats = await list_chats(session, tid)
                current = next(
                    (c for c in cur_chats if c.is_active), None,
                )
                if current is not None:
                    prev_was_temp = current.is_temporary
                    if (
                        not prev_was_temp
                        and current.message_count >= 2
                    ):
                        msgs = await load_recent(
                            session, current.id, limit=30,
                        )
                        prev_summary = await llm_helpers.summarise_for_switch(
                            messages=msgs,
                            user_id=user_tag,
                            api_key=api_key,
                        )
                        if prev_summary:
                            await update_summary(
                                session, current.id, prev_summary,
                            )
                    if prev_was_temp:
                        prev_id_to_purge = current.id
                # Now flip the pointer.
                await switch_active(session, tid, target.id)
                # And nuke the temp chat AFTER the pointer flip so
                # cascade doesn't fire on the active row.
                if prev_id_to_purge is not None:
                    await hard_delete_chat(session, prev_id_to_purge)
                await session.commit()
        except ChatNotFound:
            await message.answer("Чат не найден.")
            return
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "chat_commands.switch_failed", tid=tid, error=str(exc),
            )
            await message.answer(f"💬 Сбой при переключении: {exc}")
            return

        await reload_for_active_chat(redis, tid, session_factory)

        title = target.title or "(без названия)"
        text = f"💬 Переключено на <code>{title}</code>."
        if prev_was_temp:
            text += "\n\n<i>⏱ Временный чат удалён.</i>"
        elif prev_summary:
            text += (
                "\n\n<b>Выжимка предыдущего диалога:</b>\n"
                f"<i>{prev_summary}</i>"
            )
        await message.answer(text, parse_mode="HTML")

    return router


__all__ = ["create_chat_router"]
