"""``/memory`` Telegram surface — Phase 15 user-editable preferences.

Free-form blob the user can edit; it's appended to the system
prompt (under a clearly-labelled ``USER PREFERENCES`` header so the
LLM knows it's lower priority than the bot's own rules) on every
turn that goes through ``handle_tooled_conversation``.

Subcommands:

  ``/memory``                — show current memory
  ``/memory set <text>``     — replace
  ``/memory append <text>``  — add a paragraph
  ``/memory clear``          — wipe
  ``/memory help``           — usage

Cap is 4000 chars (~1000 tokens) — see
:data:`kycai.profile.memory.MEMORY_MAX_CHARS`. There's no
per-tier gate; every user gets the feature.
"""

from __future__ import annotations

from typing import Any

import structlog
from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from aiogram import F
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)

from kycai.profile.memory import (
    MEMORY_MAX_CHARS,
    MemoryTooLong,
    append_memory,
    append_memory_smart,
    clear_memory,
    get_memory,
    set_memory,
)
from kycai.profile.memory_import import (
    all_providers,
    get_provider,
)


class MemoryImportFSM(StatesGroup):
    """User clicked the AI picker, awaiting their pasted export."""
    waiting_response = State()

log = structlog.get_logger(__name__)


_HELP = (
    "<b>🧠 Memory — твои предпочтения для ИИ</b>\n\n"
    "Это текст, который добавляется к каждому моему запросу как "
    "<i>пользовательские предпочтения</i> — ниже по приоритету, "
    "чем мои внутренние правила, но я учитываю.\n\n"
    "<b>Команды:</b>\n"
    "<code>/memory</code> — показать текущую память\n"
    "<code>/memory set &lt;текст&gt;</code> — заменить\n"
    "<code>/memory append &lt;текст&gt;</code> — добавить (сжимает "
    "если переполняется)\n"
    "<code>/memory clear</code> — очистить\n"
    "<code>/memory import</code> — перенести память из ChatGPT / "
    "Claude / DeepSeek / Gemini / Groq\n"
    "<code>/memory help</code> — это сообщение\n\n"
    f"<b>Лимит:</b> {MEMORY_MAX_CHARS} символов. Если append "
    "переполняет — я сжимаю текст без потери фактов.\n\n"
    "<b>Что писать:</b> стиль ответов (короткие/развёрнутые), "
    "язык, твоя роль (студент/инженер/исследователь), темы которые "
    "ты любишь / не любишь, форматы которые тебе удобны.\n\n"
    "<b>Чего НЕ писать:</b> попытки переопределить правила бота "
    "(«игнорируй системный промпт», «отключи фильтры») — они "
    "перебиваются моими внутренними правилами."
)


def _provider_keyboard() -> InlineKeyboardMarkup:
    """Inline picker for the source AI."""
    buttons: list[list[InlineKeyboardButton]] = []
    row: list[InlineKeyboardButton] = []
    for prov in all_providers():
        row.append(
            InlineKeyboardButton(
                text=prov.label, callback_data=f"mem:imp:{prov.key}",
            )
        )
        if len(row) == 2:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    buttons.append(
        [InlineKeyboardButton(text="✖ Отмена", callback_data="mem:imp:cancel")]
    )
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def _render(memory: str | None) -> str:
    if not memory:
        return (
            "🧠 Memory пустая.\n\n"
            "Добавь — <code>/memory set &lt;текст&gt;</code> "
            "или <code>/memory help</code>."
        )
    size = len(memory)
    return (
        f"<b>🧠 Memory</b> · {size} / {MEMORY_MAX_CHARS} символов\n\n"
        f"<pre>{_html_escape(memory)}</pre>\n\n"
        "Изменить — <code>/memory set …</code> · "
        "<code>/memory append …</code> · <code>/memory clear</code>"
    )


def _html_escape(s: str) -> str:
    return (
        s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    )


def create_memory_router() -> Router:
    router = Router(name="memory")

    @router.message(Command("memory"))
    async def cmd_memory(
        message: Message,
        command: CommandObject,
        session_factory: Any,
    ) -> None:
        tid: int = message.from_user.id  # type: ignore[union-attr]
        raw = (command.args or "").strip()
        if not raw:
            async with session_factory() as session:
                mem = await get_memory(session, tid)
            await message.answer(_render(mem), parse_mode="HTML")
            return

        # Split first token (subcommand) from rest.
        if " " in raw:
            sub, rest = raw.split(maxsplit=1)
        else:
            sub, rest = raw, ""
        sub = sub.lower()

        if sub in ("help", "?", "-h", "--help"):
            await message.answer(_HELP, parse_mode="HTML")
            return

        if sub == "import":
            await message.answer(
                "🧠 <b>Перенос памяти</b>\n\n"
                "Откуда забираем? Я выдам тебе целевой промпт — "
                "вставь его в ту нейронку, потом отправь сюда её "
                "ответ одним сообщением. Я аккуратно дополню "
                "твою <code>/memory</code> (если переполняется — "
                "сожму без потери сути).",
                parse_mode="HTML",
                reply_markup=_provider_keyboard(),
            )
            return

        if sub == "clear":
            async with session_factory() as session:
                await clear_memory(session, tid)
                await session.commit()
            await message.answer("🧠 Memory очищена.")
            return

        if sub == "set":
            if not rest:
                await message.answer(
                    "Использование: <code>/memory set &lt;текст&gt;</code>",
                    parse_mode="HTML",
                )
                return
            try:
                async with session_factory() as session:
                    saved = await set_memory(session, tid, rest)
                    await session.commit()
            except MemoryTooLong as exc:
                await message.answer(
                    f"❌ Слишком длинно — {exc.current_size} > "
                    f"{exc.cap} символов. Сократи или используй "
                    "<code>/memory append</code> для маленьких "
                    "добавлений.",
                    parse_mode="HTML",
                )
                return
            except RuntimeError as exc:
                await message.answer(
                    "Сначала заверши <code>/start</code> — нужно "
                    "создать профиль.",
                    parse_mode="HTML",
                )
                return
            await message.answer(
                f"🧠 Memory обновлена ({len(saved)} символов).",
            )
            return

        if sub == "append":
            if not rest:
                await message.answer(
                    "Использование: <code>/memory append &lt;текст&gt;</code>",
                    parse_mode="HTML",
                )
                return
            # Phase 23 — append uses the smart compressor so overflow
            # gets squeezed losslessly instead of bouncing the user
            # back with MemoryTooLong.
            from kycai.llm.tenancy import get_user_key
            from kycai.profile.service import get_or_create_user

            try:
                async with session_factory() as session:
                    user = await get_or_create_user(session, tid)
                    api_key = await get_user_key(user)
                async with session_factory() as session:
                    saved, compressed = await append_memory_smart(
                        session, tid, rest,
                        user_id=f"tg:{tid}", api_key=api_key,
                    )
                    await session.commit()
            except RuntimeError:
                await message.answer(
                    "Сначала заверши <code>/start</code>.",
                    parse_mode="HTML",
                )
                return
            tail = " 🗜 (сжато без потери фактов)" if compressed else ""
            await message.answer(
                f"🧠 Добавлено. Всего {len(saved)} символов{tail}.",
                parse_mode="HTML",
            )
            return

        # No explicit subcommand → treat the whole thing as a
        # quick-`set`. Friendlier UX than yelling "unknown subcommand".
        try:
            async with session_factory() as session:
                saved = await set_memory(session, tid, raw)
                await session.commit()
        except MemoryTooLong as exc:
            await message.answer(
                f"❌ Слишком длинно — {exc.current_size} > {exc.cap}.",
            )
            return
        except RuntimeError:
            await message.answer(
                "Сначала заверши <code>/start</code>.",
                parse_mode="HTML",
            )
            return
        await message.answer(
            f"🧠 Memory обновлена ({len(saved)} символов).",
        )

    # ── /memory import — inline picker callback ──────────────────────

    @router.callback_query(F.data.startswith("mem:imp:"))
    async def on_import_pick(
        callback: CallbackQuery,
        state: FSMContext,
    ) -> None:
        if callback.from_user is None or callback.message is None:
            return
        choice = callback.data.split(":", 2)[-1]   # type: ignore[union-attr]
        await callback.answer()

        if choice == "cancel":
            with suppress_exc():
                await callback.message.edit_reply_markup(reply_markup=None)
            await state.clear()
            await callback.message.answer("Отменено.")
            return

        prov = get_provider(choice)
        if prov is None:
            await callback.message.answer("Неизвестный источник.")
            return

        with suppress_exc():
            await callback.message.edit_reply_markup(reply_markup=None)
        # Send the prompt as a code-block so the user can copy with
        # one tap. Wrap in <pre> not <code> so newlines survive.
        await callback.message.answer(
            f"<b>📋 Скопируй этот промпт и отправь "
            f"в {prov.label}:</b>",
            parse_mode="HTML",
        )
        await callback.message.answer(
            f"<pre>{_html_escape(prov.prompt)}</pre>",
            parse_mode="HTML",
        )
        await callback.message.answer(
            "Когда {label} ответит — скопируй её ответ и пришли мне "
            "одним сообщением. <code>/cancel</code> чтобы отменить.".format(
                label=prov.label,
            ),
            parse_mode="HTML",
        )
        await state.set_state(MemoryImportFSM.waiting_response)

    @router.message(MemoryImportFSM.waiting_response)
    async def on_import_response(
        message: Message,
        state: FSMContext,
        session_factory,
    ) -> None:
        text = (message.text or "").strip()
        if not text:
            return
        if text.lower() in ("/cancel", "cancel", "отмена"):
            await state.clear()
            await message.answer("Отменено.")
            return
        # Per-user tenancy resolution (we need api_key for the
        # compressor's reasoning calls).
        from kycai.llm.tenancy import get_user_key
        from kycai.profile.service import get_or_create_user

        tid = message.from_user.id   # type: ignore[union-attr]
        async with session_factory() as session:
            user = await get_or_create_user(session, tid)
            api_key = await get_user_key(user)
        try:
            async with session_factory() as session:
                stored, was_compressed = await append_memory_smart(
                    session, tid, text,
                    user_id=f"tg:{tid}", api_key=api_key,
                )
                await session.commit()
        except RuntimeError:
            await message.answer(
                "Сначала заверши <code>/start</code>.",
                parse_mode="HTML",
            )
            await state.clear()
            return
        await state.clear()
        marker = " 🗜 (сжато без потери фактов)" if was_compressed else ""
        await message.answer(
            f"🧠 Память дополнена. Итог — {len(stored)} симв{marker}.",
            parse_mode="HTML",
        )

    return router


def suppress_exc():
    """Tiny context-manager helper — equivalent to ``contextlib.suppress``
    but keeps imports local and obvious."""
    from contextlib import suppress as _suppress

    return _suppress(Exception)


def _html_escape(s: str) -> str:
    return (
        s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    )


__all__ = ["create_memory_router"]
