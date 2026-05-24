"""Еженедельный отчёт по запросам к ИИ (на двух языках)."""
import asyncio
import logging
import time
from aiogram import Bot

from app.config import Config
from app import redis_client
from app.database import db
from app.ui.i18n import t

logger = logging.getLogger(__name__)

WEEKLY_REPORT_REDIS_KEY = "weekly_ai_report:last_sent"
WEEKLY_INTERVAL_SEC = 7 * 24 * 3600  # 7 дней


def _format_weekly_report(lang: str, stats: dict[str, int]) -> str:
    total = stats.get("github", 0) + stats.get("pdf", 0) + stats.get("excel", 0) + stats.get("photo", 0)
    lines = [
        t(lang, "report_weekly_ai_title"),
        "",
        t(lang, "report_weekly_ai_github").format(count=stats.get("github", 0)),
        t(lang, "report_weekly_ai_pdf").format(count=stats.get("pdf", 0)),
        t(lang, "report_weekly_ai_excel").format(count=stats.get("excel", 0)),
        t(lang, "report_weekly_ai_photo").format(count=stats.get("photo", 0)),
        "",
        t(lang, "report_weekly_ai_total").format(total=total),
    ]
    return "\n".join(lines)


async def send_weekly_ai_report_if_due(bot: Bot) -> None:
    """Если прошло 7 дней с последнего отчёта — отправить админам и обновить ключ в Redis."""
    if not redis_client.redis:
        return
    try:
        last = await redis_client.redis.get(WEEKLY_REPORT_REDIS_KEY)
        now = time.time()
        if last is not None:
            try:
                last_ts = float(last)
                if now - last_ts < WEEKLY_INTERVAL_SEC:
                    return
            except (ValueError, TypeError):
                pass
        stats = await db.get_ai_stats_weekly()
        for admin_id in Config.ADMIN_IDS:
            try:
                user = await db.get_user(admin_id)
                lang = (user.get("language") or "ru") if user else "ru"
                text = _format_weekly_report(lang, stats)
                await bot.send_message(admin_id, text)
            except Exception as e:
                logger.warning("Weekly report send to %s: %s", admin_id, e)
        await redis_client.redis.set(WEEKLY_REPORT_REDIS_KEY, str(now), ex=WEEKLY_INTERVAL_SEC + 86400)
    except Exception as e:
        logger.exception("Weekly AI report: %s", e)


async def weekly_report_loop(bot: Bot) -> None:
    """Фоновая задача: раз в сутки проверять, пора ли слать еженедельный отчёт."""
    while True:
        try:
            await asyncio.sleep(86400)  # 24 ч
            await send_weekly_ai_report_if_due(bot)
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.exception("Weekly report loop: %s", e)
