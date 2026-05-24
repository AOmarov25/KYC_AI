"""Telegram /note subcommand router for the Obsidian vault (Phase 8A).

A single entry-point `/note` command dispatches to subcommands:

    /note new <title>
        body on the second line and onwards
    /note list [page]
    /note open <slug_or_id>
    /note edit <slug_or_id>
        new body on the second line and onwards (Phase 8A: full-body replace)
    /note delete <slug_or_id>
    /note rename <slug_or_id> <new title>
    /note tags <slug_or_id> add|remove|set <tag> [tag …]
    /note search <query>

Rate limiting
-------------
A per-user, per-day counter lives in Redis under
`vault:ops:{telegram_id}:{YYYY-MM-DD}`. Each write op (new / edit / delete /
rename / tags) bumps it. Reads are unmetered so a user who hits their cap can
still browse what they have.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from kycai.config.plans import get_vault_feature, get_vault_limit
from kycai.db.queries import get_user_plan
from kycai.profile.service import find_user_id_by_telegram
from kycai.vault.repository import (
    NoteNotFound,
    RevisionConflict,
    RevisionNotFound,
    VaultError,
    VaultFeatureDisabled,
    VaultQuotaExceeded,
    VaultRepository,
)
from kycai.vault.search import hybrid_search

logger = logging.getLogger(__name__)


# ── plumbing helpers ──────────────────────────────────────────────────────────


def _today_key() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


async def _rate_limit_check_and_bump(redis: Any, telegram_id: int, plan: str) -> bool:
    """Return True if the write op is allowed. Bumps the counter on allow.

    Failures talking to Redis degrade open — the vault still works even if the
    counter service is unavailable.
    """
    cap = get_vault_limit(plan, "note_ops_per_day")
    if cap == -1:
        return True  # unlimited tier

    key = f"vault:ops:{telegram_id}:{_today_key()}"
    try:
        new_count = await redis.incr(key)
        if new_count == 1:
            # 48h TTL — covers UTC day boundaries comfortably.
            await redis.expire(key, 48 * 3600)
    except Exception:  # pragma: no cover - best effort
        logger.warning("vault rate-limit Redis error, failing open", exc_info=True)
        return True

    if new_count > cap:
        # Roll back the increment so subsequent reads of the counter are honest.
        try:
            await redis.decr(key)
        except Exception:
            pass
        return False
    return True


def _build_repository(session: Any, settings: Any) -> VaultRepository:
    return VaultRepository(session, Path(settings.workspace_root))


# ── formatting helpers ────────────────────────────────────────────────────────


def _format_note_line(note) -> str:
    tags_str = f" [{', '.join(note.tags)}]" if note.tags else ""
    return f"• <b>{_escape_html(note.title)}</b>{_escape_html(tags_str)}  <code>/{note.slug}</code>"


def _format_note_detail(note, body: str) -> str:
    tags_str = ", ".join(note.tags) if note.tags else "—"
    created = note.created_at.strftime("%Y-%m-%d %H:%M")
    updated = note.updated_at.strftime("%Y-%m-%d %H:%M")
    # Keep the message body short enough not to blow past Telegram's 4096 limit.
    preview = body if len(body) <= 3500 else body[:3500] + "\n…"
    return (
        f"📝 <b>{_escape_html(note.title)}</b>\n"
        f"<i>slug:</i> <code>{note.slug}</code>  "
        f"<i>id:</i> <code>{note.id}</code>\n"
        f"<i>tags:</i> {_escape_html(tags_str)}\n"
        f"<i>rev:</i> {note.revision}  "
        f"<i>created:</i> {created}  "
        f"<i>updated:</i> {updated}\n\n"
        f"{_escape_html(preview)}"
    )


def _escape_html(s: str) -> str:
    return (
        s.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _split_title_and_body(raw: str) -> tuple[str, str]:
    """Split `Title\\n\\nBody` pattern. Body may be empty."""
    parts = raw.split("\n", 1)
    title = parts[0].strip()
    body = parts[1].strip() if len(parts) > 1 else ""
    return title, body


# ── subcommand implementations ────────────────────────────────────────────────


async def _handle_new(
    message: Message,
    args: str,
    session_factory: Any,
    redis: Any,
    settings: Any,
) -> None:
    if not args:
        await message.answer(
            "Использование: /note new &lt;заголовок&gt;\n"
            "На следующей строке — тело заметки (опционально).",
        )
        return

    title, body = _split_title_and_body(args)
    if not title:
        await message.answer("Заголовок не может быть пустым.")
        return

    tid = message.from_user.id  # type: ignore[union-attr]

    async with session_factory() as s:
        plan = await get_user_plan(s, redis, tid)
        user_id = await find_user_id_by_telegram(s, tid)
        if user_id is None:
            await message.answer("Пользователь не зарегистрирован. Отправьте /start.")
            return

        if not await _rate_limit_check_and_bump(redis, tid, plan):
            await message.answer(
                "🚫 Дневной лимит операций с заметками исчерпан. "
                "Попробуйте завтра или перейдите на старший тариф /upgrade.",
            )
            return

        repo = _build_repository(s, settings)
        try:
            note = await repo.create_note(
                user_id=user_id,
                telegram_id=tid,
                title=title,
                body=body,
                tags=None,
                plan=plan,
            )
        except VaultFeatureDisabled:
            await message.answer("🚫 Заметки недоступны на вашем тарифе.")
            return
        except VaultQuotaExceeded as e:
            await message.answer(
                f"🚫 Лимит превышен: {e.limit_type} {e.current}/{e.maximum}.",
            )
            return
        except VaultError as e:
            await message.answer(f"Ошибка: {_escape_html(str(e))}")
            return

    await message.answer(
        f"✅ Создана заметка «{_escape_html(note.title)}»\n"
        f"<code>/{note.slug}</code>  <code>{note.id}</code>\n"
        f"Используйте /note open {note.slug} чтобы открыть, "
        f"/note edit {note.slug} чтобы изменить.",
    )


async def _send_chunked(send_fn: Any, text: str, *, limit: int = 4000) -> None:
    # Telegram caps messages at 4096 chars; split at '\n' so each
    # _format_note_line (self-closing <b>/<code>) stays balanced.
    if len(text) <= limit:
        await send_fn(text)
        return
    chunks: list[str] = []
    buf: list[str] = []
    buf_len = 0
    for line in text.split("\n"):
        sep = 1 if buf else 0
        if buf and buf_len + sep + len(line) > limit:
            chunks.append("\n".join(buf))
            buf = [line]
            buf_len = len(line)
        else:
            buf.append(line)
            buf_len += sep + len(line)
    if buf:
        chunks.append("\n".join(buf))
    for chunk in chunks:
        if len(chunk) > limit:
            for i in range(0, len(chunk), limit):
                await send_fn(chunk[i : i + limit])
        else:
            await send_fn(chunk)


async def _handle_list(
    message: Message,
    args: str,
    session_factory: Any,
    redis: Any,
    settings: Any,
) -> None:
    """List notes — optionally filtered by folder.

    Argument grammar (Phase 10A):
        /note list                — all notes, grouped by folder
        /note list 2              — page 2 of all notes, grouped
        /note list work           — only notes in folder 'work'
        /note list work 2         — page 2 of folder 'work'
        /note list inbox          — only inbox (folder NULL)
    """
    from kycai.vault.folders import (
        INBOX_LABEL,
        FolderError,
        display_folder,
        group_by_folder,
        normalize_folder,
    )

    page = 1
    folder_filter: object = VaultRepository._ALL_FOLDERS  # type: ignore[attr-defined]
    folder_label: str | None = None  # what to show in the header

    raw = args.strip()
    if raw:
        tokens = raw.split()
        # Last token MAY be a page number; everything else is the folder.
        try:
            page = int(tokens[-1])
            folder_tokens = tokens[:-1]
        except ValueError:
            folder_tokens = tokens

        if folder_tokens:
            requested = " ".join(folder_tokens)
            if requested.lower() == INBOX_LABEL:
                folder_filter = None
                folder_label = INBOX_LABEL
            else:
                try:
                    folder_filter = normalize_folder(requested)
                    folder_label = folder_filter
                except FolderError as e:
                    await message.answer(f"⚠️ {_escape_html(str(e))}")
                    return

    page_size = 20

    tid = message.from_user.id  # type: ignore[union-attr]
    async with session_factory() as s:
        user_id = await find_user_id_by_telegram(s, tid)
        if user_id is None:
            await message.answer("Пользователь не зарегистрирован. Отправьте /start.")
            return

        repo = _build_repository(s, settings)
        notes, total = await repo.list_notes(
            user_id,
            page=page,
            page_size=page_size,
            folder=folder_filter,
        )

    if total == 0:
        if folder_label:
            await message.answer(
                f"📭 В папке <b>{_escape_html(folder_label)}</b> заметок нет."
            )
        else:
            await message.answer(
                "📭 Заметок пока нет. Создайте первую: /note new &lt;заголовок&gt;"
            )
        return

    last_page = (total + page_size - 1) // page_size

    if folder_label is not None:
        header = (
            f"📂 <b>{_escape_html(folder_label)}</b>: {total} — "
            f"стр. {min(page, last_page)}/{last_page}"
        )
        body = "\n".join(_format_note_line(n) for n in notes)
    else:
        # Group by folder when listing across all folders.
        header = (
            f"📂 Заметок: {total} — стр. {min(page, last_page)}/{last_page}"
        )
        grouped = group_by_folder(notes)
        sections = []
        for folder_name, items in grouped.items():
            icon = "📥" if folder_name == INBOX_LABEL else "📁"
            sections.append(
                f"\n{icon} <b>{_escape_html(folder_name)}</b> ({len(items)})\n"
                + "\n".join("  " + _format_note_line(n) for n in items)
            )
        body = "\n".join(sections).lstrip("\n")

    nav = []
    suffix = f" {folder_label}" if folder_label else ""
    if page > 1:
        nav.append(f"/note list{suffix} {page - 1}")
    if page < last_page:
        nav.append(f"/note list{suffix} {page + 1}")
    nav_line = ("\n\n" + " | ".join(nav)) if nav else ""
    await _send_chunked(message.answer, f"{header}\n\n{body}{nav_line}")


async def _handle_folder(
    message: Message,
    args: str,
    session_factory: Any,
    redis: Any,
    settings: Any,
) -> None:
    """`/note folder <slug|id> <new_folder|inbox>` — move a note.

    Two forms:
        /note folder <slug|id>            — show current folder
        /note folder <slug|id> work       — move to folder 'work'
        /note folder <slug|id> inbox      — move back to inbox (NULL)
    """
    from kycai.vault.folders import (
        INBOX_LABEL,
        FolderError,
        display_folder,
        normalize_folder,
    )
    from kycai.vault.repository import NoteNotFound

    parts = args.split(None, 1)
    if not parts:
        await message.answer(
            "Использование: <code>/note folder &lt;slug|id&gt; [folder|inbox]</code>"
        )
        return

    identifier = parts[0]
    new_folder_raw = parts[1].strip() if len(parts) > 1 else None

    tid = message.from_user.id  # type: ignore[union-attr]
    async with session_factory() as s:
        user_id = await find_user_id_by_telegram(s, tid)
        if user_id is None:
            await message.answer("Пользователь не зарегистрирован.")
            return

        repo = _build_repository(s, settings)

        if new_folder_raw is None:
            try:
                note = await repo.get_note_by_slug_or_id(user_id, identifier)
            except NoteNotFound:
                await message.answer(f"Заметка {_escape_html(identifier)} не найдена.")
                return
            await message.answer(
                f"📁 Текущая папка: <b>{_escape_html(display_folder(note.folder))}</b>"
            )
            return

        if new_folder_raw.lower() == INBOX_LABEL:
            new_folder: str | None = None
        else:
            try:
                new_folder = normalize_folder(new_folder_raw)
            except FolderError as e:
                await message.answer(f"⚠️ {_escape_html(str(e))}")
                return

        try:
            note = await repo.move_to_folder(user_id, identifier, new_folder)
        except NoteNotFound:
            await message.answer(f"Заметка {_escape_html(identifier)} не найдена.")
            return

        plan = await get_user_plan(s, redis, tid)

    from kycai.vault.metrics import vault_note_move_total

    vault_note_move_total.labels(tier=plan).inc()

    await message.answer(
        f"✅ Перемещено: <b>{_escape_html(note.slug)}</b> → "
        f"<b>{_escape_html(display_folder(note.folder))}</b>"
    )


async def _handle_edit(
    message: Message,
    args: str,
    session_factory: Any,
    redis: Any,
    settings: Any,
) -> None:
    ident_and_body = args.split("\n", 1)
    identifier = ident_and_body[0].strip()
    new_body = ident_and_body[1] if len(ident_and_body) > 1 else ""
    if not identifier:
        await message.answer(
            "Использование: /note edit &lt;slug|id&gt;\n"
            "Новое содержимое — со следующей строки.",
        )
        return
    if not new_body.strip():
        await message.answer(
            "Пустое содержимое. Добавьте текст со следующей строки после команды.",
        )
        return

    tid = message.from_user.id  # type: ignore[union-attr]
    async with session_factory() as s:
        plan = await get_user_plan(s, redis, tid)
        user_id = await find_user_id_by_telegram(s, tid)
        if user_id is None:
            await message.answer("Пользователь не зарегистрирован.")
            return
        if not await _rate_limit_check_and_bump(redis, tid, plan):
            await message.answer("🚫 Дневной лимит операций с заметками исчерпан.")
            return

        repo = _build_repository(s, settings)
        try:
            # Fetch the live row so we can use its current revision as
            # `expected_revision` (optimistic-lock surface). The caller is
            # already "seeing" the latest rev because of the read above.
            note = await repo.get_note_by_slug_or_id(user_id, identifier)
            updated = await repo.update_note(
                user_id=user_id,
                telegram_id=tid,
                identifier=identifier,
                new_body=new_body,
                expected_revision=note.revision,
                plan=plan,
            )
        except NoteNotFound:
            await message.answer("📭 Заметка не найдена.")
            return
        except RevisionConflict as e:
            await message.answer(
                f"⚠️ Заметка была изменена кем-то ещё "
                f"(rev {e.expected} → {e.actual}). "
                f"Откройте заново через /note open {_escape_html(identifier)}.",
            )
            return
        except VaultFeatureDisabled:
            await message.answer("🚫 Заметки недоступны на вашем тарифе.")
            return
        except VaultQuotaExceeded as e:
            await message.answer(
                f"🚫 Лимит превышен: {e.limit_type} {e.current}/{e.maximum}.",
            )
            return

    await message.answer(
        f"✅ Обновлено (rev → {updated.revision}): "
        f"<code>/{updated.slug}</code>",
    )


def _confirm_delete_markup(identifier: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🗑 Удалить",
                    callback_data=f"note:del:{identifier}",
                ),
                InlineKeyboardButton(
                    text="✖ Отмена",
                    callback_data="note:cancel",
                ),
            ]
        ]
    )


async def _handle_delete(
    message: Message,
    args: str,
    session_factory: Any,
    redis: Any,
    settings: Any,
) -> None:
    identifier = args.strip()
    if not identifier:
        await message.answer("Использование: /note delete &lt;slug|id&gt;")
        return

    tid = message.from_user.id  # type: ignore[union-attr]
    async with session_factory() as s:
        user_id = await find_user_id_by_telegram(s, tid)
        if user_id is None:
            await message.answer("Пользователь не зарегистрирован.")
            return
        repo = _build_repository(s, settings)
        try:
            note = await repo.get_note_by_slug_or_id(user_id, identifier)
        except NoteNotFound:
            await message.answer("📭 Заметка не найдена.")
            return

    await message.answer(
        f"⚠️ Удалить заметку «{_escape_html(note.title)}»?\n"
        f"<code>/{note.slug}</code>\n"
        f"<i>Удаление можно отменить в течение 30 дней.</i>",
        reply_markup=_confirm_delete_markup(note.slug),
    )


async def handle_delete_callback(
    callback: CallbackQuery,
    session_factory: Any,
    redis: Any,
    settings: Any,
) -> None:
    """Inline-keyboard callback for /note delete confirmations."""
    data = callback.data or ""
    if data == "note:cancel":
        await callback.answer("Отмена")
        if callback.message:
            await callback.message.edit_text("✖ Удаление отменено.")
        return

    if not data.startswith("note:del:"):
        await callback.answer()
        return

    identifier = data[len("note:del:") :]
    tid = callback.from_user.id  # type: ignore[union-attr]

    async with session_factory() as s:
        plan = await get_user_plan(s, redis, tid)
        user_id = await find_user_id_by_telegram(s, tid)
        if user_id is None:
            await callback.answer("Пользователь не зарегистрирован.", show_alert=True)
            return
        if not await _rate_limit_check_and_bump(redis, tid, plan):
            await callback.answer(
                "🚫 Дневной лимит исчерпан.", show_alert=True
            )
            return

        repo = _build_repository(s, settings)
        try:
            await repo.delete_note(user_id, tid, identifier, plan=plan)
        except NoteNotFound:
            await callback.answer("📭 Заметка не найдена.", show_alert=True)
            return
        except VaultError as e:
            await callback.answer(f"Ошибка: {e}", show_alert=True)
            return

    await callback.answer("Удалено")
    if callback.message:
        await callback.message.edit_text(f"🗑 Заметка <code>{_escape_html(identifier)}</code> удалена.")


async def _handle_rename(
    message: Message,
    args: str,
    session_factory: Any,
    redis: Any,
    settings: Any,
) -> None:
    parts = args.split(None, 1)
    if len(parts) < 2:
        await message.answer(
            "Использование: /note rename &lt;slug|id&gt; &lt;новый заголовок&gt;",
        )
        return
    identifier, new_title = parts[0].strip(), parts[1].strip()
    if not identifier or not new_title:
        await message.answer(
            "И slug/id, и новый заголовок обязательны.",
        )
        return

    tid = message.from_user.id  # type: ignore[union-attr]
    async with session_factory() as s:
        plan = await get_user_plan(s, redis, tid)
        user_id = await find_user_id_by_telegram(s, tid)
        if user_id is None:
            await message.answer("Пользователь не зарегистрирован.")
            return
        if not await _rate_limit_check_and_bump(redis, tid, plan):
            await message.answer("🚫 Дневной лимит операций с заметками исчерпан.")
            return

        repo = _build_repository(s, settings)
        try:
            note = await repo.rename_note(
                user_id=user_id,
                telegram_id=tid,
                identifier=identifier,
                new_title=new_title,
                plan=plan,
            )
        except NoteNotFound:
            await message.answer("📭 Заметка не найдена.")
            return
        except VaultFeatureDisabled:
            await message.answer("🚫 Заметки недоступны на вашем тарифе.")
            return
        except VaultError as e:
            await message.answer(f"Ошибка: {_escape_html(str(e))}")
            return

    await message.answer(
        f"✅ Переименовано: «{_escape_html(note.title)}» "
        f"<code>/{note.slug}</code>  (rev {note.revision})",
    )


async def _handle_tags(
    message: Message,
    args: str,
    session_factory: Any,
    redis: Any,
    settings: Any,
) -> None:
    parts = args.split(None, 2)
    if len(parts) < 2:
        await message.answer(
            "Использование:\n"
            "  /note tags &lt;slug|id&gt; add &lt;tag&gt; [tag …]\n"
            "  /note tags &lt;slug|id&gt; remove &lt;tag&gt; [tag …]\n"
            "  /note tags &lt;slug|id&gt; set &lt;tag&gt; [tag …]",
        )
        return

    identifier = parts[0].strip()
    op = parts[1].lower()
    tag_blob = parts[2] if len(parts) == 3 else ""
    new_tags = [t.strip() for t in tag_blob.split() if t.strip()]

    if op not in ("add", "remove", "set"):
        await message.answer("Операция должна быть add/remove/set.")
        return
    if op != "remove" and not new_tags:
        # `set` with no tags explicitly clears; require at least one arg for
        # add/remove. For clarity we ask for at least one tag on set too.
        await message.answer("Нужен хотя бы один тег.")
        return

    tid = message.from_user.id  # type: ignore[union-attr]
    async with session_factory() as s:
        plan = await get_user_plan(s, redis, tid)
        user_id = await find_user_id_by_telegram(s, tid)
        if user_id is None:
            await message.answer("Пользователь не зарегистрирован.")
            return
        if not await _rate_limit_check_and_bump(redis, tid, plan):
            await message.answer("🚫 Дневной лимит операций с заметками исчерпан.")
            return

        repo = _build_repository(s, settings)
        try:
            note = await repo.get_note_by_slug_or_id(user_id, identifier)
        except NoteNotFound:
            await message.answer("📭 Заметка не найдена.")
            return

        if op == "add":
            merged = list(dict.fromkeys([*note.tags, *new_tags]))
        elif op == "remove":
            merged = [t for t in note.tags if t not in new_tags]
        else:  # set
            merged = list(dict.fromkeys(new_tags))

        try:
            note = await repo.set_tags(
                user_id=user_id,
                telegram_id=tid,
                identifier=identifier,
                tags=merged,
                plan=plan,
            )
        except VaultFeatureDisabled:
            await message.answer("🚫 Заметки недоступны на вашем тарифе.")
            return
        except VaultError as e:
            await message.answer(f"Ошибка: {_escape_html(str(e))}")
            return

    tags_str = ", ".join(note.tags) if note.tags else "—"
    await message.answer(
        f"✅ Теги обновлены для <code>/{note.slug}</code>: {_escape_html(tags_str)}",
    )


async def _handle_search(
    message: Message,
    args: str,
    session_factory: Any,
    redis: Any,
    settings: Any,
) -> None:
    """Search the user's vault.

    RAG-enabled tiers (Pro / ZeroClaw / Enterprise) get hybrid search
    across chunk embeddings + BM25, returning snippets that include the
    matching passage and the heading path. Free tier stays on the
    Phase 8A keyword-over-title fallback.
    """
    query = args.strip()
    if not query:
        await message.answer("Использование: /note search &lt;запрос&gt;")
        return

    tid = message.from_user.id  # type: ignore[union-attr]
    async with session_factory() as s:
        plan = await get_user_plan(s, redis, tid)
        user_id = await find_user_id_by_telegram(s, tid)
        if user_id is None:
            await message.answer("Пользователь не зарегистрирован.")
            return

        if get_vault_feature(plan, "rag"):
            try:
                hits = await hybrid_search(s, user_id, query, top_k=5, tier=plan)
            except Exception as e:  # pragma: no cover - defensive
                logger.warning("vault.search hybrid failed: %s", e)
                hits = []

            if not hits:
                await message.answer(
                    f"🔍 По запросу «{_escape_html(query)}» ничего не найдено."
                )
                return

            lines = [f"🔍 Найдено: {len(hits)} (гибридный поиск)"]
            for r in hits:
                heading = (
                    " › ".join(r.heading_path) if r.heading_path else "(без заголовка)"
                )
                snippet = r.chunk_content.replace("\n", " ").strip()
                if len(snippet) > 160:
                    snippet = snippet[:160] + "…"
                lines.append(
                    f"• <b>{_escape_html(r.note_title)}</b> "
                    f"(<i>{_escape_html(heading)}</i>)  "
                    f"<code>/{r.note_slug}</code>\n"
                    f"  <i>{_escape_html(snippet)}</i>"
                )
            await message.answer("\n".join(lines))
            return

        # Free tier — Phase 8A keyword fallback.
        repo = _build_repository(s, settings)
        hits = await repo.search_keyword(user_id, tid, query, limit=10, plan=plan)

    if not hits:
        await message.answer(f"🔍 По запросу «{_escape_html(query)}» ничего не найдено.")
        return

    lines = [f"🔍 Найдено: {len(hits)} (поиск по заголовку)"]
    for note, snippet in hits:
        preview = snippet.replace("\n", " ")
        if len(preview) > 120:
            preview = preview[:120] + "…"
        lines.append(
            f"• <b>{_escape_html(note.title)}</b>  "
            f"<code>/{note.slug}</code>\n  {_escape_html(preview)}"
        )
    await message.answer("\n".join(lines))


async def _handle_open(
    message: Message,
    args: str,
    session_factory: Any,
    redis: Any,
    settings: Any,
) -> None:
    identifier = args.strip()
    if not identifier:
        await message.answer("Использование: /note open &lt;slug или id&gt;")
        return

    tid = message.from_user.id  # type: ignore[union-attr]
    async with session_factory() as s:
        user_id = await find_user_id_by_telegram(s, tid)
        if user_id is None:
            await message.answer("Пользователь не зарегистрирован.")
            return

        repo = _build_repository(s, settings)
        try:
            note, content = await repo.read_note_file(user_id, tid, identifier)
        except NoteNotFound:
            await message.answer("📭 Заметка не найдена.")
            return
        except VaultError as e:
            await message.answer(f"Ошибка: {_escape_html(str(e))}")
            return

    await message.answer(_format_note_detail(note, content.body))


# ── backlinks / broken links (Phase 10B) ──────────────────────────────────────


async def _handle_backlinks(
    message: Message,
    args: str,
    session_factory: Any,
    redis: Any,
    settings: Any,
) -> None:
    """`/note backlinks <slug|id>` — list notes linking TO this one."""
    from kycai.vault.link_queries import get_backlinks

    identifier = args.strip()
    if not identifier:
        await message.answer(
            "Использование: <code>/note backlinks &lt;slug|id&gt;</code>"
        )
        return

    tid = message.from_user.id  # type: ignore[union-attr]
    async with session_factory() as s:
        user_id = await find_user_id_by_telegram(s, tid)
        if user_id is None:
            await message.answer("Пользователь не зарегистрирован.")
            return

        repo = _build_repository(s, settings)
        try:
            note = await repo.get_note_by_slug_or_id(user_id, identifier)
        except NoteNotFound:
            await message.answer(
                f"Заметка <code>{_escape_html(identifier)}</code> не найдена."
            )
            return

        backlinks = await get_backlinks(s, user_id=user_id, note_id=note.id)

    if not backlinks:
        await message.answer(
            f"⬅ Ни одна заметка не ссылается на "
            f"<b>{_escape_html(note.title)}</b>."
        )
        return

    header = (
        f"⬅ <b>{len(backlinks)}</b> ссылок на "
        f"<b>{_escape_html(note.title)}</b>:"
    )
    body = "\n".join(_format_note_line(n) for n in backlinks)
    await message.answer(f"{header}\n\n{body}")


_BROKEN_PAGE_SIZE = 20


async def _handle_broken(
    message: Message,
    args: str,
    session_factory: Any,
    redis: Any,
    settings: Any,
) -> None:
    """`/note broken [page]` — list outgoing wikilinks that don't resolve."""
    from kycai.vault.link_queries import get_broken_links

    page = 1
    parts = args.split()
    if parts:
        try:
            page = max(1, int(parts[0]))
        except ValueError:
            await message.answer("Неверный номер страницы. Пример: /note broken 2")
            return

    tid = message.from_user.id  # type: ignore[union-attr]
    async with session_factory() as s:
        user_id = await find_user_id_by_telegram(s, tid)
        if user_id is None:
            await message.answer("Пользователь не зарегистрирован.")
            return

        # Over-fetch by one to detect "next page exists".
        offset = (page - 1) * _BROKEN_PAGE_SIZE
        rows = await get_broken_links(
            s, user_id=user_id, limit=offset + _BROKEN_PAGE_SIZE + 1
        )

        # Resolve source note titles for nicer output. One query, no N+1.
        source_ids = {row.source_note_id for row in rows}
        titles: dict[Any, str] = {}
        if source_ids:
            from kycai.db.models import UserNote

            stmt = sa.select(UserNote.id, UserNote.title, UserNote.slug).where(
                UserNote.id.in_(source_ids),
                UserNote.user_id == user_id,
            )
            for row in (await s.execute(stmt)).all():
                titles[row.id] = f"{row.title} ({row.slug})"

    page_rows = rows[offset : offset + _BROKEN_PAGE_SIZE]
    has_more = len(rows) > offset + _BROKEN_PAGE_SIZE

    if not page_rows:
        if page == 1:
            await message.answer("🔗 Сломанных ссылок нет — всё подключено.")
        else:
            await message.answer(f"Страница {page} пуста. Всего ломаных: меньше.")
        return

    lines = [
        f"🔗 <b>Сломанные ссылки</b> — страница {page}",
        "",
    ]
    for row in page_rows:
        source_label = titles.get(row.source_note_id, "?")
        lines.append(
            f"• в <b>{_escape_html(source_label)}</b> → "
            f"<code>[[{_escape_html(row.target_slug)}]]</code>"
        )

    if has_more:
        lines.append("")
        lines.append(f"<i>Следующая страница: /note broken {page + 1}</i>")

    await message.answer("\n".join(lines))


# ── history / rollback (Phase 10C) ────────────────────────────────────────────


_HISTORY_PAGE_SIZE = 20


def _format_history_line(rev) -> str:
    """One-line entry for a revision in the history list."""
    ts = rev.created_at.strftime("%Y-%m-%d %H:%M") if rev.created_at else "?"
    size_kb = rev.size_bytes / 1024.0
    return f"• rev={rev.revision_num} ({ts}) — {size_kb:.1f} KB"


async def _handle_history(
    message: Message,
    args: str,
    session_factory: Any,
    redis: Any,
    settings: Any,
) -> None:
    """`/note history <slug|id> [rev_num]` — list or show a revision.

    Without ``rev_num`` the call lists the most recent revisions
    (newest first). With ``rev_num`` the command renders the body
    captured at that revision — useful before running ``/note rollback``.
    """
    parts = args.split()
    if not parts:
        await message.answer(
            "Использование: <code>/note history &lt;slug|id&gt; [rev]</code>"
        )
        return

    identifier = parts[0]
    specific_rev: int | None = None
    if len(parts) >= 2:
        try:
            specific_rev = int(parts[1])
        except ValueError:
            await message.answer(
                "Номер ревизии должен быть целым. Пример: /note history slug 3"
            )
            return

    tid = message.from_user.id  # type: ignore[union-attr]
    async with session_factory() as s:
        user_id = await find_user_id_by_telegram(s, tid)
        if user_id is None:
            await message.answer("Пользователь не зарегистрирован.")
            return
        repo = _build_repository(s, settings)

        if specific_rev is not None:
            try:
                note, rev = await repo.get_revision_snapshot(
                    user_id, identifier, specific_rev
                )
            except NoteNotFound:
                await message.answer("📭 Заметка не найдена.")
                return
            except RevisionNotFound:
                await message.answer(
                    f"📭 Ревизия {specific_rev} не найдена."
                )
                return
            body = rev.body or ""
            preview = body if len(body) <= 1500 else body[:1500] + "…"
            header = (
                f"📜 <b>{_escape_html(note.title)}</b> — "
                f"rev={rev.revision_num}\n"
                f"<i>{rev.created_at.strftime('%Y-%m-%d %H:%M')}</i>"
            )
            await message.answer(
                f"{header}\n\n<pre>{_escape_html(preview)}</pre>"
            )
            return

        try:
            note, revs = await repo.list_revisions(
                user_id, identifier, limit=_HISTORY_PAGE_SIZE
            )
        except NoteNotFound:
            await message.answer("📭 Заметка не найдена.")
            return

    if not revs:
        await message.answer(
            f"📜 У <b>{_escape_html(note.title)}</b> пока нет истории — "
            f"это первая ревизия (rev={note.revision})."
        )
        return

    lines = [
        f"📜 <b>{_escape_html(note.title)}</b> — "
        f"{len(revs)} ревизий (текущая rev={note.revision})",
        "",
    ]
    for r in revs:
        lines.append(_format_history_line(r))
    lines.append("")
    lines.append(
        f"<i>Показать: /note history {note.slug} &lt;rev&gt;</i>"
    )
    lines.append(
        f"<i>Откатить: /note rollback {note.slug} &lt;rev&gt;</i>"
    )
    await message.answer("\n".join(lines))


async def _handle_rollback(
    message: Message,
    args: str,
    session_factory: Any,
    redis: Any,
    settings: Any,
) -> None:
    """`/note rollback <slug|id> <rev_num>` — restore a past revision.

    Uses ``VaultRepository.rollback_to_revision`` which routes through
    ``update_note`` — meaning the pre-rollback body is itself
    snapshotted, so "undo the rollback" is possible.
    """
    parts = args.split()
    if len(parts) < 2:
        await message.answer(
            "Использование: <code>/note rollback &lt;slug|id&gt; &lt;rev&gt;</code>"
        )
        return

    identifier = parts[0]
    try:
        target_rev = int(parts[1])
    except ValueError:
        await message.answer("Номер ревизии должен быть целым.")
        return

    tid = message.from_user.id  # type: ignore[union-attr]
    async with session_factory() as s:
        plan = await get_user_plan(s, redis, tid)
        user_id = await find_user_id_by_telegram(s, tid)
        if user_id is None:
            await message.answer("Пользователь не зарегистрирован.")
            return
        if not await _rate_limit_check_and_bump(redis, tid, plan):
            await message.answer("🚫 Дневной лимит операций с заметками исчерпан.")
            return

        repo = _build_repository(s, settings)
        try:
            updated = await repo.rollback_to_revision(
                user_id=user_id,
                telegram_id=tid,
                identifier=identifier,
                revision_num=target_rev,
                plan=plan,
            )
        except NoteNotFound:
            await message.answer("📭 Заметка не найдена.")
            return
        except RevisionNotFound:
            await message.answer(
                f"📭 Ревизия {target_rev} не найдена."
            )
            return
        except RevisionConflict as e:
            await message.answer(
                f"⚠️ Заметка была изменена (rev {e.expected} → {e.actual}). "
                f"Откройте заново через /note open."
            )
            return
        except VaultFeatureDisabled:
            await message.answer("🚫 Заметки недоступны на вашем тарифе.")
            return
        except VaultQuotaExceeded as e:
            await message.answer(
                f"🚫 Лимит превышен: {e.limit_type} {e.current}/{e.maximum}."
            )
            return

    await message.answer(
        f"↩️ Откачено к rev={target_rev}. "
        f"Новая текущая rev={updated.revision} (предыдущая сохранена в истории)."
    )


# ── subcommand dispatch ───────────────────────────────────────────────────────


_SUBCOMMANDS: dict[str, Any] = {
    "new": _handle_new,
    "list": _handle_list,
    "open": _handle_open,
    "edit": _handle_edit,
    "delete": _handle_delete,
    "rename": _handle_rename,
    "tags": _handle_tags,
    "search": _handle_search,
    "folder": _handle_folder,
    "backlinks": _handle_backlinks,
    "broken": _handle_broken,
    "history": _handle_history,
    "rollback": _handle_rollback,
}


async def handle_note(
    message: Message,
    command: CommandObject,
    session_factory: Any,
    redis: Any,
    settings: Any,
) -> None:
    """Main /note dispatcher."""
    raw = command.args or ""
    parts = raw.split(None, 1)
    if not parts:
        await message.answer(_HELP)
        return

    sub = parts[0].lower()
    args = parts[1] if len(parts) > 1 else ""

    handler = _SUBCOMMANDS.get(sub)
    if handler is None:
        await message.answer(_HELP)
        return

    try:
        await handler(message, args, session_factory, redis, settings)
    except RevisionConflict as e:  # pragma: no cover - part-2+ surfaces this
        await message.answer(
            f"⚠️ Заметка была изменена (rev {e.expected} → {e.actual}). "
            f"Откройте заново через /note open.",
        )
    except Exception:
        logger.exception("vault /note handler error")
        await message.answer("Внутренняя ошибка. Попробуйте ещё раз.")


_HELP = (
    "<b>📝 Заметки</b>\n\n"
    "Работа с твоим vault — просто и без лишнего.\n\n"
    "<b>Основное:</b>\n"
    "• <code>/note new &lt;title&gt;</code> — создать (текст со следующей строки)\n"
    "• <code>/note list [page]</code> — список заметок\n"
    "• <code>/note open &lt;id&gt;</code> — открыть\n"
    "• <code>/note edit &lt;id&gt;</code> — изменить\n"
    "• <code>/note delete &lt;id&gt;</code> — удалить\n\n"
    "<b>Организация:</b>\n"
    "• <code>/note folder &lt;id&gt; [folder|inbox]</code> — переместить\n"
    "• <code>/note rename &lt;id&gt; &lt;title&gt;</code> — переименовать\n"
    "• <code>/note tags &lt;id&gt; add|remove|set &lt;tag…&gt;</code> — теги\n\n"
    "<b>Поиск и связи:</b>\n"
    "• <code>/note search &lt;запрос&gt;</code> — поиск\n"
    "• <code>/note backlinks &lt;id&gt;</code> — ссылки на заметку\n"
    "• <code>/note broken</code> — битые ссылки\n\n"
    "<b>История:</b>\n"
    "• <code>/note history &lt;id&gt;</code> — версии\n"
    "• <code>/note rollback &lt;id&gt; &lt;rev&gt;</code> — откат\n\n"
    "Всё сохраняется с версиями — можно вернуться к любой точке."
)


# ── router factory ────────────────────────────────────────────────────────────


def create_note_router() -> Router:
    router = Router(name="note_commands")
    router.message.register(handle_note, Command("note"))
    router.callback_query.register(
        handle_delete_callback,
        F.data.startswith("note:"),
    )
    return router
