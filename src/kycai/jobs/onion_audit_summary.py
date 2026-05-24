"""Daily admin summary of /onionKyc pipeline activity (Phase 27 C5).

Aggregates the previous 24h of ``onion_call_log`` rows and posts a
compact Telegram summary to every configured admin chat
(``settings.admin_telegram_ids``).

Schedule: daily at 06:30 UTC. The exact time is arbitrary — picked
to land after backup at 02:30 and before the European workday so
admins see the summary on first chat-app open.

Output shape (one Telegram message)::

    🧅 onionKyc — суточная сводка
    Период: 2026-04-26 06:30 UTC → 2026-04-27 06:30 UTC

    Всего вызовов: 24
      ├ search:  18 (✓ 16 / ⏱ 1 / ⚠ 1)
      ├ dive:     5 (✓ 5)
      └ map:      1 (✓ 1)

    Hard-block: 1 запрос
      └ csam: 1

    Уникальные пользователи: 3 (tid 12345, 67890, 13579)
    .onion URLs / clearnet: 3 / 3
    Суммарное время darknet-fetch: 142s

The job fails closed: a DB error or Telegram delivery error logs at
WARNING but does not raise — never wedge the scheduler.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

import structlog
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import select

from kycai.config import get_settings
from kycai.db.models import OnionCallLog
from kycai.db.session import build_engine, build_session_factory
from kycai.jobs.scheduler import get_scheduler

logger = structlog.get_logger(__name__)

JOB_ID = "onion_audit_summary"


async def run_once() -> str:
    """Execute one daily summary cycle. Returns the formatted message
    (also posted to admins). Used directly by an admin /onkyc_summary
    command for ad-hoc inspection.
    """
    settings = get_settings()
    engine = build_engine(settings.database_url)
    session_factory = build_session_factory(engine)

    cutoff_end = datetime.now(timezone.utc)
    cutoff_start = cutoff_end - timedelta(hours=24)

    rows: list[OnionCallLog] = []
    try:
        async with session_factory() as session:
            stmt = (
                select(OnionCallLog)
                .where(OnionCallLog.created_at >= cutoff_start)
                .where(OnionCallLog.created_at < cutoff_end)
                .order_by(OnionCallLog.created_at.asc())
            )
            result = await session.execute(stmt)
            rows = list(result.scalars().all())
    except Exception as exc:  # noqa: BLE001
        logger.warning("onion_audit_summary.query_failed", error=str(exc))
    finally:
        await engine.dispose()

    summary = _format_summary(rows, cutoff_start, cutoff_end)
    await _post_to_admins(summary, settings.admin_telegram_ids)
    return summary


def _format_summary(
    rows: list[OnionCallLog],
    start: datetime,
    end: datetime,
) -> str:
    parts: list[str] = []
    parts.append("🧅 <b>onionKyc — суточная сводка</b>")
    parts.append(
        f"<i>{start.strftime('%Y-%m-%d %H:%M')} → "
        f"{end.strftime('%Y-%m-%d %H:%M')} UTC</i>\n"
    )

    if not rows:
        parts.append("Нет вызовов за последние 24 часа.")
        return "\n".join(parts)

    total = len(rows)
    parts.append(f"<b>Всего вызовов:</b> {total}\n")

    # Per-action breakdown with status counts.
    by_action: dict[str, Counter[str]] = defaultdict(Counter)
    for r in rows:
        by_action[r.action][r.status] += 1

    action_emoji = {"search": "🔍", "dive": "🌐", "map": "🗺"}
    for action in ("search", "dive", "map"):
        statuses = by_action.get(action)
        if not statuses:
            continue
        sub = sum(statuses.values())
        bits = []
        if statuses.get("success"):
            bits.append(f"✓ {statuses['success']}")
        if statuses.get("blocked"):
            bits.append(f"🛡 {statuses['blocked']}")
        if statuses.get("timeout"):
            bits.append(f"⏱ {statuses['timeout']}")
        if statuses.get("error"):
            bits.append(f"⚠ {statuses['error']}")
        emoji = action_emoji.get(action, "•")
        parts.append(
            f"  {emoji} <b>{action}</b>: {sub} ({' / '.join(bits)})"
        )
    parts.append("")

    # Hard-block tally.
    blocked = [r for r in rows if r.status == "blocked"]
    if blocked:
        cats: Counter[str] = Counter()
        for r in blocked:
            for c in (r.blocked_categories or []):
                cats[c] += 1
        parts.append(f"<b>Hard-block:</b> {len(blocked)} запросов")
        for cat, n in cats.most_common():
            parts.append(f"  └ <code>{cat}</code>: {n}")
        parts.append("")

    # Distinct user / onion-vs-clearnet / total fetch time.
    distinct_users = {r.telegram_id for r in rows if r.telegram_id}
    onion_count = sum(1 for r in rows if r.is_onion_url)
    clearnet_count = sum(
        1 for r in rows if (r.action in ("dive", "map")) and not r.is_onion_url
    )
    total_seconds = sum(float(r.duration_s or 0) for r in rows)

    parts.append(
        f"<b>Уникальных пользователей:</b> {len(distinct_users)}"
    )
    if distinct_users:
        sample = sorted(distinct_users)[:8]
        parts.append("  tid: " + ", ".join(f"<code>{t}</code>" for t in sample))
    parts.append(
        f"<b>.onion / clearnet (dive+map):</b> {onion_count} / {clearnet_count}"
    )
    parts.append(
        f"<b>Суммарное время darknet-fetch:</b> {total_seconds:.0f}s"
    )

    return "\n".join(parts)


async def _post_to_admins(message: str, admin_ids: list[int]) -> None:
    if not admin_ids:
        logger.info("onion_audit_summary.no_admin_ids_configured")
        return
    try:
        from aiogram import Bot
        from aiogram.client.session.aiohttp import AiohttpSession
        from aiogram.client.default import DefaultBotProperties
        from aiogram.enums import ParseMode

        settings = get_settings()
        proxy_url = settings.telegram_proxy_url or None
        session = AiohttpSession(proxy=proxy_url) if proxy_url else AiohttpSession()
        bot = Bot(
            token=settings.telegram_bot_token,
            session=session,
            default=DefaultBotProperties(parse_mode=ParseMode.HTML),
        )
        try:
            for tid in admin_ids:
                try:
                    await bot.send_message(
                        chat_id=tid,
                        text=message,
                        disable_web_page_preview=True,
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "onion_audit_summary.delivery_failed",
                        tid=tid,
                        error=str(exc),
                    )
        finally:
            await bot.session.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning("onion_audit_summary.bot_init_failed", error=str(exc))


def register() -> None:
    """Register the daily summary job at 06:30 UTC."""
    scheduler = get_scheduler()
    scheduler.add_job(
        run_once,
        trigger=CronTrigger(hour=6, minute=30),
        id=JOB_ID,
        replace_existing=True,
    )
    logger.info(
        "onion_audit_summary_registered",
        schedule="daily 06:30 UTC",
    )


__all__ = ["JOB_ID", "register", "run_once"]
