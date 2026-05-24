"""``/micro`` Telegram surface — direct UX over the per-user
microsandbox (Phase 13).

Subcommands:

  ``/micro``                 — status (running? bytes used / quota)
  ``/micro run <command>``   — execute a one-liner (truncated output
                                inline; longer output → file)
  ``/micro ls [path]``       — list ``/workspace`` (default = root)
  ``/micro reset``           — destroy the workspace volume + restart
                                a fresh container next time
  ``/micro help``            — usage

Free / pro tiers see a clear "upgrade" message instead of a 500.

The LLM-driven path (``micro_*`` tools) covers the same surface
plus file IO; the slash commands exist for power users who want a
quick shell prompt without going through the chat model.
"""

from __future__ import annotations

import shlex
from typing import Any

import structlog
from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import BufferedInputFile, Message

from kycai.cloud.provisioning import is_eligible
from kycai.db.queries import get_user_plan
from kycai.microsandbox.profile import (
    EXEC_TIMEOUT_SEC,
    MEMORY_BYTES,
    PIDS_LIMIT,
    WORKSPACE_QUOTA_BYTES,
)
from kycai.microsandbox.runtime import (
    MicroSandboxError,
    exec_command,
    list_dir,
    reset_workspace,
    status,
)

log = structlog.get_logger(__name__)


_HELP_TEXT = (
    "<b>🧩 Micro — изолированная sandbox-среда</b>\n\n"
    "Маленькая VPS-lite на пользователя: "
    "128 MB RAM · 0.01 CPU · 64 PIDs · 512 MB /workspace (tmpfs, "
    "ephemeral) · <b>без интернета</b> · seccomp + drop-all-caps. "
    "Persistence — через личное cloud-хранилище: ИИ сама подтянет "
    "файлы из <code>/cloud</code> в sandbox и положит результат "
    "обратно.\n\n"
    "<b>Команды:</b>\n"
    "<code>/micro</code> — статус и квота\n"
    "<code>/micro run &lt;команда&gt;</code> — выполнить shell-команду "
    "(до 30 мин, 64 KB stdout)\n"
    "<code>/micro ls [папка]</code> — содержимое /workspace\n"
    "<code>/micro reset</code> — пересоздать чистый workspace\n"
    "<code>/micro help</code> — это сообщение\n\n"
    "<b>Через чат:</b> можно просто попросить — "
    "«запусти питон-скрипт», «посчитай по этим данным», "
    "«загрузи csv из cloud, сделай join, сохрани результат в "
    "cloud» — ИИ сама вызовет нужные tools.\n\n"
    "<b>Что нельзя:</b> внешние HTTP/DNS, тяжёлые ML-задачи, "
    "сервера, &gt; 30 сек на одну задачу. Ephemeral workspace: "
    "после простоя 5 минут или /micro reset — всё в /workspace "
    "пропадёт (но cloud-файлы целы)."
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


async def _eligibility_or_reject(
    message: Message,
    *,
    session_factory: Any,
    redis: Any,
    tid: int,
) -> str | None:
    """Return *plan* if eligible, else None after sending a reject message."""
    async with session_factory() as session:
        plan = await get_user_plan(session, redis, tid)
    if not is_eligible(plan):
        await message.answer(
            "🧩 Micro-sandbox доступен на тарифе "
            f"<b>enterprise</b>. Текущий план — <b>{plan}</b>.",
            parse_mode="HTML",
        )
        return None
    return plan


async def _send_status(
    message: Message, *, session_factory: Any, redis: Any, tid: int,
) -> None:
    plan = await _eligibility_or_reject(
        message, session_factory=session_factory, redis=redis, tid=tid,
    )
    if plan is None:
        return
    try:
        st = await status(tid)
    except MicroSandboxError as exc:
        await message.answer(f"🧩 Не удалось получить статус: {exc}")
        return
    used_h = _format_size(st.workspace_bytes)
    total_h = _format_size(st.workspace_quota_bytes)
    pct = (
        st.workspace_bytes / st.workspace_quota_bytes * 100.0
        if st.workspace_quota_bytes > 0
        else 0.0
    )
    running = "🟢 запущен" if st.running else "⚪ остановлен"
    started = (
        st.started_at.strftime("%Y-%m-%d %H:%M:%S UTC")
        if st.started_at
        else "—"
    )
    await message.answer(
        "<b>🧩 Micro — статус</b>\n"
        f"Тариф: <b>{plan}</b>\n"
        f"Контейнер: {running}\n"
        f"Запущен: {started}\n"
        f"Workspace: {used_h} / {total_h} ({pct:.1f}%)\n"
        f"Лимиты: {MEMORY_BYTES // (1024 * 1024)} MB RAM · "
        f"{PIDS_LIMIT} PIDs · {EXEC_TIMEOUT_SEC} с / задача\n\n"
        "Подсказки: <code>/micro run …</code>, "
        "<code>/micro ls</code>, <code>/micro reset</code>, "
        "<code>/micro help</code>.",
        parse_mode="HTML",
    )


_TG_INLINE_LIMIT = 3_500   # Telegram message hard cap is 4096; leave room for tags.


async def _send_run(
    message: Message,
    *,
    session_factory: Any,
    redis: Any,
    tid: int,
    command: str,
    timeout: int,
) -> None:
    plan = await _eligibility_or_reject(
        message, session_factory=session_factory, redis=redis, tid=tid,
    )
    if plan is None:
        return
    try:
        result = await exec_command(tid, command, timeout=timeout)
    except MicroSandboxError as exc:
        await message.answer(f"🧩 Ошибка: {exc}")
        return

    header = (
        f"<b>exit={result.exit_code}</b>"
        f" · {result.duration_s:.2f}s"
        + (" · ⏱ timeout" if result.timed_out else "")
        + (" · ✂ truncated" if result.truncated else "")
    )
    body = (result.stdout or "") + (
        f"\n--- stderr ---\n{result.stderr}" if result.stderr.strip() else ""
    )
    if not body.strip():
        body = "(пустой вывод)"

    pretty = f"{header}\n<pre>{_html_escape(body)}</pre>"
    if len(pretty) <= _TG_INLINE_LIMIT:
        await message.answer(pretty, parse_mode="HTML")
        return

    # Long output → ship as file, with a one-line summary inline.
    payload = body.encode("utf-8", errors="replace")
    try:
        await message.answer_document(
            BufferedInputFile(payload, filename="micro_run.txt"),
            caption=header,
            parse_mode="HTML",
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("micro_run.send_failed", tid=tid, error=str(exc))
        await message.answer("🧩 Не удалось отправить вывод — повторите позже.")


def _html_escape(s: str) -> str:
    return (
        s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    )


async def _send_ls(
    message: Message,
    *,
    session_factory: Any,
    redis: Any,
    tid: int,
    path: str,
) -> None:
    plan = await _eligibility_or_reject(
        message, session_factory=session_factory, redis=redis, tid=tid,
    )
    if plan is None:
        return
    try:
        entries = await list_dir(tid, path)
    except MicroSandboxError as exc:
        await message.answer(f"🧩 Ошибка: {exc}")
        return
    if not entries:
        await message.answer(
            f"🧩 <code>/workspace/{path or ''}</code> — пусто.",
            parse_mode="HTML",
        )
        return
    lines = [f"<b>🧩 /workspace/{path or ''}</b>"]
    for e in entries[:50]:
        if e["is_dir"]:
            lines.append(f"📁 <code>{e['name']}/</code>")
        else:
            lines.append(
                f"📄 <code>{e['name']}</code> · "
                f"{_format_size(e['size_bytes'])}"
            )
    if len(entries) > 50:
        lines.append(f"… и ещё {len(entries) - 50}")
    await message.answer("\n".join(lines), parse_mode="HTML")


async def _send_reset(
    message: Message, *, session_factory: Any, redis: Any, tid: int,
) -> None:
    plan = await _eligibility_or_reject(
        message, session_factory=session_factory, redis=redis, tid=tid,
    )
    if plan is None:
        return
    try:
        await reset_workspace(tid)
    except MicroSandboxError as exc:
        await message.answer(f"🧩 Ошибка при сбросе: {exc}")
        return
    await message.answer(
        "🧩 Workspace сброшен. Свежий контейнер запустится "
        "при следующем <code>/micro run …</code>.",
        parse_mode="HTML",
    )


def create_micro_router() -> Router:
    """The router. Caller registers it in the dispatcher next to /cloud."""
    router = Router(name="micro")

    @router.message(Command("micro"))
    async def cmd_micro(
        message: Message,
        command: CommandObject,
        session_factory: Any,
        redis: Any,
    ) -> None:
        tid = message.from_user.id  # type: ignore[union-attr]
        raw = (command.args or "").strip()
        if not raw:
            await _send_status(
                message, session_factory=session_factory, redis=redis, tid=tid,
            )
            return

        try:
            argv = shlex.split(raw)
        except ValueError:
            argv = raw.split()
        sub = argv[0].lower() if argv else ""
        rest = argv[1:]

        if sub in ("help", "?", "-h", "--help"):
            await message.answer(_HELP_TEXT, parse_mode="HTML")
            return
        if sub in ("run", "exec", "sh", "bash", "$"):
            if not rest:
                await message.answer(
                    "Использование: <code>/micro run &lt;команда&gt;</code>",
                    parse_mode="HTML",
                )
                return
            # The user can quote a multi-word command with shlex; we
            # join the remaining argv back into a single string so the
            # runtime ``sh -c`` sees the original intent.
            cmd = " ".join(rest)
            await _send_run(
                message,
                session_factory=session_factory,
                redis=redis,
                tid=tid,
                command=cmd,
                timeout=EXEC_TIMEOUT_SEC,
            )
            return
        if sub in ("ls", "list", "dir"):
            path = rest[0] if rest else ""
            await _send_ls(
                message, session_factory=session_factory, redis=redis,
                tid=tid, path=path,
            )
            return
        if sub in ("reset", "wipe", "purge"):
            await _send_reset(
                message, session_factory=session_factory, redis=redis, tid=tid,
            )
            return

        await message.answer(
            f"Неизвестная подкоманда: <code>{sub}</code>. "
            "См. <code>/micro help</code>.",
            parse_mode="HTML",
        )

    return router


__all__ = ["create_micro_router"]
