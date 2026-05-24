"""
Сервис рассылки: idempotency (broadcast_runs), Redis lock, retry при 429/ошибках, pause/resume/stop.
Delivery report %, predictive stop по block_rate.
"""
import asyncio
import logging
from aiogram import Bot
from aiogram.exceptions import TelegramRetryAfter, TelegramAPIError

from app.config import Config
from app.database import db
from app.ui.i18n import t
from app.utils.redis_lock import (
    acquire_broadcast_lock,
    release_broadcast_lock,
    is_broadcast_paused,
    is_broadcast_stopped,
    set_broadcast_paused,
    set_broadcast_stopped,
    clear_broadcast_paused,
)

logger = logging.getLogger(__name__)

MAX_RETRIES = 3
RETRY_DELAY_BASE = 5
BATCH_SIZE = 50
MIN_SAMPLE_FOR_BLOCK_RATE = 10


def _pct(value: int, total: int) -> int:
    if total <= 0:
        return 0
    return round(value * 100 / total)


def _format_report(lang: str, sent: int, failed: int, blocked: int, total: int) -> str:
    if total <= 0:
        return f"sent={sent}, failed={failed}, blocked={blocked}"
    return t(lang, "broadcast_report_line").format(
        sent=sent,
        failed=failed,
        blocked=blocked,
        pct_sent=_pct(sent, total),
        pct_failed=_pct(failed, total),
        pct_blocked=_pct(blocked, total),
    )


def _is_blocked_error(e: Exception) -> bool:
    msg = (getattr(e, "message", None) or str(e)).lower()
    return "blocked" in msg or "deactivated" in msg or "forbidden" in msg


async def _send_one_with_retry(bot: Bot, user_id: int, text: str) -> str:
    """Отправить одно сообщение. Возвращает 'sent' | 'failed' | 'blocked'."""
    last_error = None
    for attempt in range(MAX_RETRIES):
        try:
            await bot.send_message(user_id, text)
            return "sent"
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after)
            last_error = e
        except TelegramAPIError as e:
            if _is_blocked_error(e):
                return "blocked"
            last_error = e
            await asyncio.sleep(RETRY_DELAY_BASE * (attempt + 1))
        except Exception as e:
            if _is_blocked_error(e):
                return "blocked"
            last_error = e
            await asyncio.sleep(RETRY_DELAY_BASE * (attempt + 1))
    logger.warning("Broadcast send failed after retries: user_id=%s %s", user_id, last_error)
    return "failed"


async def _admin_lang(admin_id: int) -> str:
    u = await db.get_user(admin_id)
    return (u.get("language") or "ru") if u else "ru"


def _report_text(lang: str, status_key: str, sent: int, failed: int, blocked: int, total: int, **extra: str) -> str:
    """Один блок текста отчёта: статус + строка с процентами."""
    line = _format_report(lang, sent, failed, blocked, total)
    status = t(lang, status_key).format(**extra) if extra else t(lang, status_key)
    return f"{status}\n\n{line}"


async def _run_loop(
    bot: Bot,
    run_id: int,
    admin_id: int,
    text: str,
    user_ids: list[int],
    start_from_index: int,
    on_progress_message: str | None,
    edit_target: tuple[int, int] | None = None,
) -> None:
    """Цикл отправки с проверкой pause/stop, predictive stop по block_rate и отчётом в %."""
    run = await db.get_broadcast_run(run_id)
    if not run or run["status"] not in (db.BROADCAST_STATUS_RUNNING, db.BROADCAST_STATUS_PAUSED):
        return

    sent = run.get("sent_count") or 0
    failed = run.get("failed_count") or 0
    blocked = run.get("blocked_count") or 0
    n = len(user_ids)
    lang = await _admin_lang(admin_id)
    limit_pct = Config.BROADCAST_BLOCK_RATE_LIMIT_PCT

    for i in range(start_from_index, n):
        if await is_broadcast_stopped(run_id):
            await db.set_broadcast_run_status(run_id, db.BROADCAST_STATUS_STOPPED)
            await db.update_broadcast_run_progress(run_id, i, sent, failed, blocked, None)
            await release_broadcast_lock()
            if on_progress_message or edit_target:
                total = sent + failed + blocked
                report = _report_text(lang, "broadcast_report_stopped", sent, failed, blocked, total)
                try:
                    if edit_target:
                        await bot.edit_message_text(report, chat_id=edit_target[0], message_id=edit_target[1])
                    else:
                        await bot.send_message(admin_id, f"{on_progress_message}\n\n{report}")
                except Exception:
                    pass
            return

        if await is_broadcast_paused(run_id):
            await db.update_broadcast_run_progress(
                run_id, i, sent, failed, blocked, db.BROADCAST_STATUS_PAUSED
            )
            await release_broadcast_lock()
            if on_progress_message or edit_target:
                total = sent + failed + blocked
                report = _report_text(lang, "broadcast_report_paused", sent, failed, blocked, total)
                try:
                    if edit_target:
                        await bot.edit_message_text(report, chat_id=edit_target[0], message_id=edit_target[1])
                    else:
                        await bot.send_message(admin_id, f"{on_progress_message}\n\n{report}")
                except Exception:
                    pass
            return

        result = await _send_one_with_retry(bot, user_ids[i], text)
        if result == "sent":
            sent += 1
        elif result == "blocked":
            blocked += 1
        else:
            failed += 1

        total_so_far = sent + failed + blocked
        if total_so_far >= MIN_SAMPLE_FOR_BLOCK_RATE and total_so_far > 0:
            block_rate = blocked * 100 / total_so_far
            if block_rate >= limit_pct:
                await set_broadcast_stopped(run_id)
                await db.set_broadcast_run_status(run_id, db.BROADCAST_STATUS_STOPPED)
                await db.update_broadcast_run_progress(run_id, i + 1, sent, failed, blocked, None)
                await release_broadcast_lock()
                if on_progress_message or edit_target:
                    report = _report_text(
                        lang, "broadcast_report_auto_stopped", sent, failed, blocked, total_so_far,
                        run_id=str(run_id), block_rate=str(round(block_rate, 1)), limit=str(limit_pct),
                    )
                    try:
                        if edit_target:
                            await bot.edit_message_text(report, chat_id=edit_target[0], message_id=edit_target[1])
                        else:
                            await bot.send_message(admin_id, report)
                    except Exception:
                        pass
                return

        if (i + 1) % BATCH_SIZE == 0:
            await db.update_broadcast_run_progress(run_id, i + 1, sent, failed, blocked, None)

    await db.update_broadcast_run_progress(
        run_id, n, sent, failed, blocked, db.BROADCAST_STATUS_DONE
    )
    await release_broadcast_lock()
    if on_progress_message or edit_target:
        total = sent + failed + blocked
        report = _report_text(lang, "broadcast_report_done", sent, failed, blocked, total)
        try:
            if edit_target:
                await bot.edit_message_text(report, chat_id=edit_target[0], message_id=edit_target[1])
            else:
                await bot.send_message(admin_id, f"{on_progress_message}\n\n{report}" if on_progress_message else report)
        except Exception:
            pass


async def start_broadcast(
    bot: Bot,
    admin_id: int,
    text: str,
    edit_target: tuple[int, int] | None = None,
) -> tuple[int | None, str | None]:
    """
    Запустить рассылку: создать run, захватить lock, запустить цикл в фоне.
    edit_target: (chat_id, message_id) — в конце отчёт подставится в это сообщение (одно сообщение).
    Возвращает (run_id, None) или (None, "сообщение об ошибке").
    """
    if not text or not text.strip():
        return None, "Нет текста"

    run_id = await db.create_broadcast_run(admin_id, text)
    got = await acquire_broadcast_lock(run_id)
    if not got:
        await db.set_broadcast_run_status(run_id, db.BROADCAST_STATUS_FAILED)
        return None, "Рассылка уже выполняется. Дождитесь завершения или нажмите «Остановить»."

    await db.set_broadcast_run_status(run_id, db.BROADCAST_STATUS_RUNNING)
    user_ids = await db.get_user_ids_for_promo_broadcast()
    if not user_ids:
        await db.set_broadcast_run_status(run_id, db.BROADCAST_STATUS_DONE)
        await release_broadcast_lock()
        return run_id, None

    await db.log_admin_action(admin_id, "broadcast", None)

    asyncio.create_task(
        _run_loop(
            bot,
            run_id,
            admin_id,
            text,
            user_ids,
            0,
            f"Рассылка #{run_id}" if not edit_target else None,
            edit_target=edit_target,
        )
    )
    return run_id, None


async def pause_broadcast(run_id: int) -> bool:
    """Поставить рассылку на паузу (флаг в Redis; цикл сам выйдет)."""
    run = await db.get_broadcast_run(run_id)
    if not run or run["status"] != db.BROADCAST_STATUS_RUNNING:
        return False
    await set_broadcast_paused(run_id)
    return True


async def resume_broadcast(bot: Bot, run_id: int, admin_id: int) -> tuple[bool, str]:
    """
    Продолжить рассылку с last_index. Возвращает (ok, error_message).
    """
    run = await db.get_broadcast_run(run_id)
    if not run:
        return False, "Рассылка не найдена"
    if run["status"] != db.BROADCAST_STATUS_PAUSED:
        return False, "Рассылка не на паузе"

    got = await acquire_broadcast_lock(run_id)
    if not got:
        return False, "Другая рассылка уже выполняется"

    await clear_broadcast_paused(run_id)
    await db.set_broadcast_run_status(run_id, db.BROADCAST_STATUS_RUNNING)
    text = run["broadcast_text"]
    user_ids = await db.get_user_ids_for_promo_broadcast()
    start_from = min(run["last_index"], len(user_ids))

    asyncio.create_task(
        _run_loop(
            bot,
            run_id,
            admin_id,
            text,
            user_ids,
            start_from,
            f"Рассылка #{run_id} (продолжение)",
            edit_target=None,
        )
    )
    return True, ""


async def stop_broadcast(run_id: int) -> bool:
    """Остановить рассылку (флаг в Redis)."""
    run = await db.get_broadcast_run(run_id)
    if not run:
        return False
    if run["status"] not in (db.BROADCAST_STATUS_RUNNING, db.BROADCAST_STATUS_PAUSED):
        return False
    await set_broadcast_stopped(run_id)
    return True


async def get_run_status_for_admin(run_id: int) -> dict | None:
    """Текущий статус run для отображения админу."""
    return await db.get_broadcast_run(run_id)
