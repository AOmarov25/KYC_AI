"""``/cloud`` Telegram surface — direct UX over the user's encrypted
Nextcloud workspace.

Subcommands:

  ``/cloud``                 — status (provisioned? quota / usage)
  ``/cloud ls [path]``       — list a folder
  ``/cloud get <path>``      — download a file into the chat
  ``/cloud rm <path>``       — delete a file or folder
  ``/cloud help``            — show usage

Free / pro users see an "upgrade your plan" message instead of a
NotImplemented error so it's clear the feature exists but isn't
included in their tier. The router itself is registered in
``bot.create_dispatcher`` next to the other ``/`` commands.

The LLM-driven path (``cloud_*`` tools in ``tool_executor``) covers
everything the slash commands do plus write/search; the slash
commands exist mostly for users who want a quick peek without going
through the chat model.
"""

from __future__ import annotations

import shlex
from typing import Any

import structlog
from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import BufferedInputFile, Message

from kycai.cloud.nextcloud import (
    CloudError,
    CloudNotFound,
    CloudUnavailable,
)
from kycai.cloud.provisioning import (
    ELIGIBLE_TIERS,
    ensure_provisioned,
    get_user_client,
)
from kycai.config.settings import get_settings
from kycai.db.queries import get_user_plan
from kycai.profile.service import get_or_create_user

log = structlog.get_logger(__name__)


_HELP_TEXT = (
    "<b>☁️ Cloud — облачное шифрованное хранилище</b>\n\n"
    "2 GB изолированного хранилища с пер-юзерным шифрованием на "
    "стороне сервера. Файлы видны только тебе.\n\n"
    "<b>Команды:</b>\n"
    "<code>/cloud</code> — статус и квота\n"
    "<code>/cloud ls [папка]</code> — содержимое папки\n"
    "<code>/cloud get &lt;путь&gt;</code> — скачать файл в чат\n"
    "<code>/cloud rm &lt;путь&gt;</code> — удалить файл / папку\n"
    "<code>/cloud help</code> — это сообщение\n\n"
    "<b>Через чат:</b> можно просто попросить — «сохрани в облако "
    "как plan.docx», «что у меня в /reports?», «прочитай notes.md» — "
    "ИИ сама вызовет нужные операции."
)


def _format_size(n: int | None) -> str:
    if n is None:
        return "—"
    f = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if f < 1024 or unit == "GB":
            return f"{f:.1f} {unit}" if unit != "B" else f"{int(f)} B"
        f /= 1024.0
    return f"{f:.1f} GB"


async def _send_status(
    message: Message, *, session_factory: Any, redis: Any, tid: int,
) -> None:
    settings = get_settings()
    async with session_factory() as session:
        user = await get_or_create_user(session, tid)
        plan = await get_user_plan(session, redis, tid)
        if plan not in ELIGIBLE_TIERS:
            await message.answer(
                "☁️ Облачное хранилище доступно на тарифе "
                "<b>enterprise</b>. Текущий план — <b>" + plan + "</b>.",
                parse_mode="HTML",
            )
            return

        try:
            creds = await ensure_provisioned(
                session=session, user=user, plan=plan, settings=settings,
            )
        except CloudUnavailable as exc:
            await message.answer(
                "☁️ Сервис временно недоступен: " + str(exc)
            )
            return
        except CloudError as exc:
            await message.answer(
                "☁️ Не удалось провижионить аккаунт: " + str(exc)
            )
            return

    if creds is None:
        await message.answer(
            "☁️ Облачное хранилище для вашего тарифа отключено."
        )
        return

    userid, password = creds

    # Live usage from Nextcloud — separate client so we don't keep
    # the DB session open while making HTTP calls.
    from kycai.cloud.nextcloud import NextcloudClient

    client = NextcloudClient(
        base_url=settings.nextcloud_url,
        username=userid,
        password=password,
    )
    try:
        usage = await client.get_usage()
        used_h = _format_size(usage.used_bytes)
        total_h = _format_size(usage.quota_bytes)
        free_h = _format_size(usage.free_bytes)
        pct = (
            (usage.used_bytes / usage.quota_bytes * 100.0)
            if usage.quota_bytes > 0
            else 0.0
        )
        usage_line = f"{used_h} / {total_h} ({pct:.1f}% занято, {free_h} свободно)"
    except CloudError as exc:
        log.warning("cloud_status.usage_failed", tid=tid, error=str(exc))
        usage_line = "—"

    await message.answer(
        "☁️ <b>Cloud — статус</b>\n"
        f"Тариф: <b>{plan}</b>\n"
        f"Аккаунт: <code>{userid}</code>\n"
        f"Использовано: {usage_line}\n\n"
        "Подсказки: <code>/cloud ls</code>, "
        "<code>/cloud get &lt;path&gt;</code>, <code>/cloud help</code>.",
        parse_mode="HTML",
    )


async def _send_listing(
    message: Message,
    *,
    session_factory: Any,
    redis: Any,
    tid: int,
    path: str,
) -> None:
    settings = get_settings()
    async with session_factory() as session:
        user = await get_or_create_user(session, tid)
        plan = await get_user_plan(session, redis, tid)
        try:
            client = await get_user_client(
                session=session, user=user, plan=plan, settings=settings,
            )
        except CloudError as exc:
            await message.answer("☁️ Ошибка: " + str(exc))
            return
    if client is None:
        await message.answer(
            "☁️ Облачное хранилище доступно на тарифе <b>enterprise</b>."
        )
        return
    try:
        entries = await client.list_dir(path)
    except CloudNotFound:
        await message.answer(f"☁️ Папка не найдена: <code>{path or '/'}</code>", parse_mode="HTML")
        return
    except CloudError as exc:
        await message.answer("☁️ Ошибка при чтении: " + str(exc))
        return

    if not entries:
        await message.answer(
            f"☁️ <code>{path or '/'}</code> — пусто.",
            parse_mode="HTML",
        )
        return

    lines = [f"☁️ <b>{path or '/'}</b>"]
    for e in entries[:50]:
        if e.is_dir:
            lines.append(f"📁 <code>{e.path}/</code>")
        else:
            lines.append(
                f"📄 <code>{e.path}</code> · "
                f"{_format_size(e.size)}"
            )
    if len(entries) > 50:
        lines.append(f"… и ещё {len(entries) - 50}")
    await message.answer("\n".join(lines), parse_mode="HTML")


async def _send_get(
    message: Message,
    *,
    session_factory: Any,
    redis: Any,
    tid: int,
    path: str,
) -> None:
    settings = get_settings()
    async with session_factory() as session:
        user = await get_or_create_user(session, tid)
        plan = await get_user_plan(session, redis, tid)
        try:
            client = await get_user_client(
                session=session, user=user, plan=plan, settings=settings,
            )
        except CloudError as exc:
            await message.answer("☁️ Ошибка: " + str(exc))
            return
    if client is None:
        await message.answer(
            "☁️ Облачное хранилище доступно на тарифе <b>enterprise</b>."
        )
        return
    try:
        blob = await client.read(path)
    except CloudNotFound:
        await message.answer(f"☁️ Файл не найден: <code>{path}</code>", parse_mode="HTML")
        return
    except CloudError as exc:
        await message.answer("☁️ Ошибка при чтении: " + str(exc))
        return
    filename = path.rsplit("/", 1)[-1] or "file"
    try:
        await message.answer_document(
            BufferedInputFile(blob, filename=filename),
            caption=f"<code>{path}</code> · {_format_size(len(blob))}",
            parse_mode="HTML",
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("cloud_get.send_failed", tid=tid, error=str(exc))
        await message.answer("☁️ Не удалось отправить файл — повторите позже.")


async def _send_rm(
    message: Message,
    *,
    session_factory: Any,
    redis: Any,
    tid: int,
    path: str,
) -> None:
    settings = get_settings()
    async with session_factory() as session:
        user = await get_or_create_user(session, tid)
        plan = await get_user_plan(session, redis, tid)
        try:
            client = await get_user_client(
                session=session, user=user, plan=plan, settings=settings,
            )
        except CloudError as exc:
            await message.answer("☁️ Ошибка: " + str(exc))
            return
    if client is None:
        await message.answer(
            "☁️ Облачное хранилище доступно на тарифе <b>enterprise</b>."
        )
        return
    try:
        await client.delete(path)
    except CloudNotFound:
        await message.answer(f"☁️ Не найдено: <code>{path}</code>", parse_mode="HTML")
        return
    except CloudError as exc:
        await message.answer("☁️ Ошибка удаления: " + str(exc))
        return
    await message.answer(f"🗑 Удалено: <code>{path}</code>", parse_mode="HTML")


def create_cloud_router() -> Router:
    """Create and return the ``/cloud`` router. Caller registers it in
    the dispatcher next to other slash-command routers."""
    router = Router(name="cloud")

    @router.message(Command("cloud"))
    async def cmd_cloud(
        message: Message,
        command: CommandObject,
        session_factory: Any,
        redis: Any,
    ) -> None:
        tid = message.from_user.id  # type: ignore[union-attr]
        raw_args = (command.args or "").strip()
        if not raw_args:
            await _send_status(
                message, session_factory=session_factory, redis=redis, tid=tid,
            )
            return

        try:
            argv = shlex.split(raw_args)
        except ValueError:
            argv = raw_args.split()
        sub = argv[0].lower()
        rest = argv[1:]

        if sub in ("help", "?", "-h", "--help"):
            await message.answer(_HELP_TEXT, parse_mode="HTML")
            return
        if sub in ("ls", "list", "dir"):
            path = rest[0] if rest else ""
            await _send_listing(
                message,
                session_factory=session_factory,
                redis=redis,
                tid=tid,
                path=path,
            )
            return
        if sub in ("get", "download", "dl"):
            if not rest:
                await message.answer(
                    "Использование: <code>/cloud get &lt;путь&gt;</code>",
                    parse_mode="HTML",
                )
                return
            await _send_get(
                message,
                session_factory=session_factory,
                redis=redis,
                tid=tid,
                path=rest[0],
            )
            return
        if sub in ("rm", "delete", "del"):
            if not rest:
                await message.answer(
                    "Использование: <code>/cloud rm &lt;путь&gt;</code>",
                    parse_mode="HTML",
                )
                return
            await _send_rm(
                message,
                session_factory=session_factory,
                redis=redis,
                tid=tid,
                path=rest[0],
            )
            return

        await message.answer(
            f"Неизвестная подкоманда: <code>{sub}</code>. "
            "См. <code>/cloud help</code>.",
            parse_mode="HTML",
        )

    return router


__all__ = ["create_cloud_router"]
