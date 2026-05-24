"""``/context`` Telegram surface — Phase 18.

Two scopes — chat and project. Each is a free-form text block,
≤ 4000 chars, injected into the system prompt below the bot's
rules and above the ``/memory`` user-memory block. The project
block applies to every chat inside the project; the chat block
to that one chat only. Both can coexist.

Subcommands:

  ``/context``                       — show current project + chat
                                        context blocks
  ``/context chat set <text>``       — replace chat block
  ``/context chat clear``            — wipe chat block
  ``/context project set <text>``    — replace project block
  ``/context project clear``         — wipe project block
  ``/context help``                  — usage

Errors:
  * No active chat → user must send any message first to
    auto-create one (``get_or_create_active`` is on the message
    path, not the command path).
  * No active project → ``/context project set`` refuses; user
    needs ``/project new`` or ``/project <n>`` first.
"""

from __future__ import annotations

import shlex
from typing import Any

import structlog
from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from kycai.chats.context import (
    CONTEXT_PROMPT_MAX_CHARS,
    ContextPromptTooLong,
    clear_chat_context,
    clear_project_context,
    get_chat_context,
    get_project_context,
    set_chat_context,
    set_project_context,
)
from kycai.chats.projects import get_active_project_id
from kycai.chats.repository import get_or_create_active
from kycai.db.queries import get_user_plan
from kycai.profile.service import get_or_create_user

log = structlog.get_logger(__name__)


_HELP = (
    "<b>🧭 Context prompt</b>\n\n"
    "Это как системный промпт, но твой и для конкретного скоупа. "
    "Применяется ниже моих правил, выше <code>/memory</code>.\n\n"
    "<b>Два уровня:</b>\n"
    "• <b>Project</b> — действует для всех чатов внутри проекта\n"
    "• <b>Chat</b> — только для активного чата\n\n"
    "<b>Команды:</b>\n"
    "<code>/context</code> — показать оба уровня\n"
    "<code>/context chat set &lt;текст&gt;</code> — задать чат-уровню\n"
    "<code>/context chat clear</code> — очистить чат-уровень\n"
    "<code>/context project set &lt;текст&gt;</code> — задать проект-уровню\n"
    "<code>/context project clear</code> — очистить проект-уровень\n"
    "<code>/context help</code> — это сообщение\n\n"
    f"<b>Лимит:</b> {CONTEXT_PROMPT_MAX_CHARS} символов на каждый.\n\n"
    "<b>Что писать:</b> «я работаю над романом про Берлин 1920-х, "
    "обращайся ко мне как к автору» (project) или «этот тред "
    "только про сцены антагониста, тон мрачный» (chat).\n\n"
    "<b>Чего НЕ писать:</b> попытки переопределить правила бота — "
    "перебиваются моими внутренними правилами."
)


def _html_escape(s: str) -> str:
    return (
        s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    )


def _render_block(label: str, text: str | None) -> str:
    if not text:
        return f"<i>{label}: пусто</i>"
    size = len(text)
    return (
        f"<b>{label}</b> · {size} / {CONTEXT_PROMPT_MAX_CHARS}\n"
        f"<pre>{_html_escape(text)}</pre>"
    )


def create_context_router() -> Router:
    router = Router(name="context")

    @router.message(Command("context"))
    async def cmd_context(
        message: Message,
        command: CommandObject,
        session_factory: Any,
        redis: Any,
    ) -> None:
        tid: int = message.from_user.id  # type: ignore[union-attr]
        raw = (command.args or "").strip()

        if not raw:
            # Show both scopes.
            async with session_factory() as session:
                await get_or_create_user(session, tid)
                plan = await get_user_plan(session, redis, tid)
                chat = await get_or_create_active(session, tid, plan=plan)
                chat_ctx = await get_chat_context(session, chat.id)
                project_id = await get_active_project_id(session, tid)
                project_ctx = (
                    await get_project_context(session, project_id)
                    if project_id is not None
                    else None
                )
                await session.commit()
            project_label = (
                "📁 Project context (текущий проект)"
                if project_id is not None
                else "📁 Project context (нет активного проекта)"
            )
            chat_label = (
                f"💬 Chat context "
                f"({chat.title or 'без названия'})"
            )
            await message.answer(
                _render_block(project_label, project_ctx) + "\n\n"
                + _render_block(chat_label, chat_ctx) + "\n\n"
                "Изменить — <code>/context chat set …</code> · "
                "<code>/context project set …</code> · "
                "<code>/context help</code>",
                parse_mode="HTML",
            )
            return

        try:
            argv = shlex.split(raw)
        except ValueError:
            argv = raw.split()
        scope = argv[0].lower() if argv else ""

        if scope in ("help", "?", "-h", "--help"):
            await message.answer(_HELP, parse_mode="HTML")
            return

        if scope not in ("chat", "project"):
            await message.answer(
                f"Неизвестный скоуп: <code>{scope}</code>. "
                "Используй <code>chat</code> или <code>project</code>. "
                "См. <code>/context help</code>.",
                parse_mode="HTML",
            )
            return

        if len(argv) < 2:
            await message.answer(
                f"Использование: <code>/context {scope} "
                "set &lt;текст&gt;</code> или "
                f"<code>/context {scope} clear</code>",
                parse_mode="HTML",
            )
            return

        action = argv[1].lower()
        rest_text = raw.split(maxsplit=2)[2] if len(argv) > 2 else ""

        if action not in ("set", "clear"):
            await message.answer(
                f"Неизвестное действие: <code>{action}</code>. "
                "Используй <code>set</code> или <code>clear</code>.",
                parse_mode="HTML",
            )
            return

        async with session_factory() as session:
            await get_or_create_user(session, tid)
            plan = await get_user_plan(session, redis, tid)
            if scope == "chat":
                chat = await get_or_create_active(
                    session, tid, plan=plan,
                )
                if action == "clear":
                    await clear_chat_context(session, chat.id)
                    await session.commit()
                    await message.answer(
                        "🧭 Chat context очищен.",
                    )
                    return
                if not rest_text.strip():
                    await message.answer(
                        "Использование: <code>/context chat set "
                        "&lt;текст&gt;</code>",
                        parse_mode="HTML",
                    )
                    return
                try:
                    saved = await set_chat_context(
                        session, chat.id, rest_text,
                    )
                    await session.commit()
                except ContextPromptTooLong as exc:
                    await message.answer(
                        f"❌ Слишком длинно — {exc.current_size} > "
                        f"{exc.cap}.",
                    )
                    return
                await message.answer(
                    f"🧭 Chat context установлен ({len(saved)} симв.)",
                )
                return

            # scope == "project"
            project_id = await get_active_project_id(session, tid)
            if project_id is None:
                await message.answer(
                    "📁 Нет активного проекта. Войди в проект через "
                    "<code>/project &lt;n&gt;</code> или создай "
                    "<code>/project new …</code>.",
                    parse_mode="HTML",
                )
                return
            if action == "clear":
                await clear_project_context(session, project_id)
                await session.commit()
                await message.answer(
                    "🧭 Project context очищен.",
                )
                return
            if not rest_text.strip():
                await message.answer(
                    "Использование: <code>/context project set "
                    "&lt;текст&gt;</code>",
                    parse_mode="HTML",
                )
                return
            try:
                saved = await set_project_context(
                    session, project_id, rest_text,
                )
                await session.commit()
            except ContextPromptTooLong as exc:
                await message.answer(
                    f"❌ Слишком длинно — {exc.current_size} > "
                    f"{exc.cap}.",
                )
                return
            await message.answer(
                f"🧭 Project context установлен ({len(saved)} симв.)",
            )

    return router


__all__ = ["create_context_router"]
