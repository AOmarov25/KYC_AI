"""Запуск отложенных рассылок по расписанию."""
import asyncio
import logging
from datetime import datetime, timezone

from aiogram import Bot

from app.database import db
from app.services import broadcast_service

logger = logging.getLogger(__name__)

CHECK_INTERVAL_SEC = 60


async def run_scheduled_broadcasts(bot: Bot) -> None:
    """Проверить scheduled_broadcasts с run_at <= now и запустить их."""
    try:
        now = datetime.now(timezone.utc)
        pending = await db.get_pending_scheduled_broadcasts(now)
        for row in pending:
            sched_id = row["id"]
            claimed = await db.claim_scheduled_broadcast(sched_id)
            if not claimed:
                continue
            admin_id = claimed["admin_id"]
            text = claimed["broadcast_text"]
            run_id, err = await broadcast_service.start_broadcast(bot, admin_id, text)
            if err:
                logger.warning("Scheduled broadcast %s start failed: %s", sched_id, err)
                try:
                    await bot.send_message(admin_id, f"Отложенная рассылка не запустилась: {err}")
                except Exception:
                    pass
    except Exception as e:
        logger.exception("run_scheduled_broadcasts: %s", e)


async def scheduled_broadcast_loop(bot: Bot) -> None:
    """Фоновая задача: раз в минуту проверять отложенные рассылки."""
    while True:
        try:
            await asyncio.sleep(CHECK_INTERVAL_SEC)
            await run_scheduled_broadcasts(bot)
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.exception("Scheduled broadcast loop: %s", e)
