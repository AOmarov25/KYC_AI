"""Telegram conflict-resolution UI — Phase 8C.

When :class:`VaultAgentContext` captures a conflict during an agent turn
(user tried to update a note at stale revision and auto-merge could not
resolve), the text handler defers to :func:`render_pending_conflicts` to
show the unified diff + three inline buttons.

Callback flow
-------------
* ``conflict:overwrite:<note_id>`` — apply the user's body at the latest
  revision, overriding current content.
* ``conflict:accept:<note_id>`` — drop the user's edit, keep current
  content unchanged.
* ``conflict:edit:<note_id>`` — show the user the current body so they can
  manually re-edit via ``/note edit``.

User-body payloads are stashed in Redis under
``vault:conflict:<tid>:<note_id>`` with a 10-minute TTL so the callback
handler can retrieve them without pushing the full note body through
Telegram's 64-byte callback_data limit.
"""
from __future__ import annotations

import json
import logging
import uuid
from pathlib import Path
from typing import Any

from aiogram import F, Router
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from kycai.db.queries import get_user_plan
from kycai.profile.service import get_or_create_user
from kycai.vault.diff_render import format_diff_header, render_unified_diff
from kycai.vault.metrics import vault_note_conflict_resolved_total
from kycai.vault.repository import (
    NoteNotFound,
    RevisionConflict,
    VaultError,
    VaultRepository,
)

log = logging.getLogger(__name__)


_CONFLICT_TTL_SECONDS = 600


def _conflict_key(tid: int, note_id: str) -> str:
    return f"vault:conflict:{tid}:{note_id}"


async def _store_user_body(
    redis: Any, tid: int, note_id: str, user_body: str
) -> None:
    try:
        await redis.set(
            _conflict_key(tid, note_id),
            user_body,
            ex=_CONFLICT_TTL_SECONDS,
        )
    except Exception as e:  # pragma: no cover - defensive
        log.warning("conflict: redis set failed: %s", e)


async def _load_user_body(
    redis: Any, tid: int, note_id: str
) -> str | None:
    try:
        raw = await redis.get(_conflict_key(tid, note_id))
    except Exception as e:  # pragma: no cover - defensive
        log.warning("conflict: redis get failed: %s", e)
        return None
    if raw is None:
        return None
    if isinstance(raw, bytes):
        return raw.decode("utf-8", errors="replace")
    return str(raw)


async def _purge_user_body(redis: Any, tid: int, note_id: str) -> None:
    try:
        await redis.delete(_conflict_key(tid, note_id))
    except Exception as e:  # pragma: no cover - defensive
        log.warning("conflict: redis delete failed: %s", e)


def _conflict_keyboard(note_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="⬆️ Перезаписать моей",
                    callback_data=f"conflict:overwrite:{note_id}",
                ),
                InlineKeyboardButton(
                    text="✅ Принять текущее",
                    callback_data=f"conflict:accept:{note_id}",
                ),
                InlineKeyboardButton(
                    text="✏️ Открыть для правки",
                    callback_data=f"conflict:edit:{note_id}",
                ),
            ]
        ]
    )


async def render_pending_conflicts(
    message: Message,
    redis: Any,
    conflicts: list[dict[str, Any]],
) -> None:
    """Render the diff + inline keyboard for every pending conflict.

    Called by the main text handler AFTER the agent loop returns when
    ``vault_ctx.pending_conflicts`` is non-empty. Stores each conflict's
    user_body in Redis so the callback handlers can recover it.
    """
    tid = message.from_user.id  # type: ignore[union-attr]
    for conflict in conflicts:
        note_id = str(conflict.get("note_id", ""))
        if not note_id:
            continue
        user_body = str(conflict.get("user_body", ""))
        current_body = str(conflict.get("current_body", ""))
        expected = int(conflict.get("expected_revision", 0))
        actual = int(conflict.get("actual_revision", 0))

        await _store_user_body(redis, tid, note_id, user_body)

        pages = render_unified_diff(
            base=current_body,
            incoming=user_body,
            label_base="текущая",
            label_incoming="ваша",
        )
        if not pages:
            # Nothing to render — user and current are identical; skip UI.
            continue

        # Send all but the last page without a keyboard
        for page in pages[:-1]:
            header = format_diff_header(page, expected, actual)
            try:
                await message.answer(
                    f"{header}\n\n{page.content}",
                    parse_mode="MarkdownV2",
                )
            except Exception as e:
                log.warning("conflict: MarkdownV2 send failed, plain: %s", e)
                await message.answer(
                    f"Conflict rev={expected} vs {actual} "
                    f"(page {page.page_num}/{page.total_pages})"
                )

        last = pages[-1]
        header = format_diff_header(last, expected, actual)
        try:
            await message.answer(
                f"{header}\n\n{last.content}",
                parse_mode="MarkdownV2",
                reply_markup=_conflict_keyboard(note_id),
            )
        except Exception as e:
            log.warning(
                "conflict: MarkdownV2 send w/ keyboard failed, plain: %s", e
            )
            await message.answer(
                f"Conflict rev={expected} vs {actual} — choose an action:",
                reply_markup=_conflict_keyboard(note_id),
            )


async def handle_conflict_callback(
    callback: CallbackQuery,
    session_factory: Any,
    redis: Any,
    settings: Any,
) -> None:
    """Route the 3 conflict-resolution button callbacks."""
    data = callback.data or ""
    if not data.startswith("conflict:"):
        await callback.answer()
        return

    parts = data.split(":", 2)
    if len(parts) != 3:
        await callback.answer("Неверная команда.", show_alert=True)
        return
    action, note_id = parts[1], parts[2]
    tid = callback.from_user.id  # type: ignore[union-attr]

    if action == "accept":
        await _purge_user_body(redis, tid, note_id)
        vault_note_conflict_resolved_total.labels(resolution="accept").inc()
        await callback.answer("Принято текущее содержимое.")
        if callback.message:
            try:
                await callback.message.edit_reply_markup(reply_markup=None)
            except Exception:
                pass
            await callback.message.answer(
                "✅ Текущая версия заметки оставлена без изменений."
            )
        return

    if action == "edit":
        await _purge_user_body(redis, tid, note_id)
        vault_note_conflict_resolved_total.labels(resolution="manual").inc()
        await callback.answer("Откройте для правки.")
        if callback.message:
            try:
                await callback.message.edit_reply_markup(reply_markup=None)
            except Exception:
                pass
            await callback.message.answer(
                f"✏️ Используйте /note edit {note_id} чтобы отредактировать "
                "заметку вручную (ваша правка не применена)."
            )
        return

    if action == "overwrite":
        user_body = await _load_user_body(redis, tid, note_id)
        if user_body is None:
            await callback.answer(
                "Срок хранения правки истёк. Повторите попытку.",
                show_alert=True,
            )
            return

        try:
            async with session_factory() as _resolve_s:
                _resolve_user = await get_or_create_user(_resolve_s, tid)
            user_id = _resolve_user.id
        except Exception as e:  # pragma: no cover - defensive
            log.warning("conflict: resolve user failed: %s", e)
            await callback.answer(
                "Не удалось определить пользователя.", show_alert=True
            )
            return

        async with session_factory() as s:
            plan = await get_user_plan(s, redis, tid)
            repo = VaultRepository(s, Path(settings.workspace_root))
            try:
                # Read current revision to pass as expected_revision and
                # force the overwrite at the latest state.
                note = await repo.get_note_by_slug_or_id(user_id, note_id)
                updated = await repo.update_note(
                    user_id=user_id,
                    telegram_id=tid,
                    identifier=note_id,
                    new_body=user_body,
                    expected_revision=note.revision,
                    plan=plan,
                )
            except NoteNotFound:
                await callback.answer("📭 Заметка не найдена.", show_alert=True)
                return
            except RevisionConflict:
                await callback.answer(
                    "Заметка снова изменилась, попробуйте ещё раз.",
                    show_alert=True,
                )
                return
            except VaultError as e:
                await callback.answer(f"Ошибка: {e}", show_alert=True)
                return

        await _purge_user_body(redis, tid, note_id)
        vault_note_conflict_resolved_total.labels(resolution="overwrite").inc()
        await callback.answer("Перезаписано.")
        if callback.message:
            try:
                await callback.message.edit_reply_markup(reply_markup=None)
            except Exception:
                pass
            await callback.message.answer(
                f"⬆️ Заметка перезаписана (rev={updated.revision})."
            )
        return

    await callback.answer("Неизвестное действие.", show_alert=True)


def create_conflict_router() -> Router:
    router = Router(name="conflict_commands")
    router.callback_query.register(
        handle_conflict_callback,
        F.data.startswith("conflict:"),
    )
    return router


__all__ = [
    "create_conflict_router",
    "handle_conflict_callback",
    "render_pending_conflicts",
]
