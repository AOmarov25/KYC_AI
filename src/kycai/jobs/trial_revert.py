"""Trial-revert job — flips expired Enterprise trials back to ``free``.

Runs every minute. A trial user is any row in ``users`` where
``trial_expires_at IS NOT NULL`` — set when the user redeems an access
code (see :mod:`kycai.access.codes`). Paid-enterprise rows keep
``trial_expires_at`` null, so the revert never touches them.

On expiry the job:

1. Sets ``users.plan = 'free'`` and ``users.trial_expires_at = NULL``.
2. Logs a :class:`SubscriptionEvent` of type ``trial_expired``.
3. Invalidates the Redis plan cache so the next request sees ``free``
   immediately — without this the cache would keep serving
   ``enterprise`` for up to ``_PLAN_CACHE_TTL`` (5 minutes) after the
   downgrade.
4. Sends the user a "trial expired" notification through the bot
   (best-effort — a blocked bot or kicked chat doesn't stop the revert).

The bot instance is obtained lazily from
:func:`kycai.telegram.bot.create_bot` so this module has no hard
dependency on bot state.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import structlog
from apscheduler.triggers.interval import IntervalTrigger
from redis.asyncio import from_url as redis_from_url
from sqlalchemy import select

from kycai.config import get_settings
from kycai.db.models import SubscriptionEvent, User, UserPlan
from kycai.db.queries import invalidate_plan_cache
from kycai.db.session import build_engine, build_session_factory
from kycai.jobs.scheduler import get_scheduler

logger = structlog.get_logger(__name__)

JOB_ID = "trial_revert"

_USER_NOTIFICATION = (
    "⛔ Твой 3-дневный Enterprise-trial закончился.\n\n"
    "Тариф переведён на free. Для продолжения работы без ограничений "
    "запроси новый код у админа."
)


async def _notify_user(tid: int, settings: Any) -> None:
    """Best-effort Telegram notification. Swallows all errors.

    Builds a one-shot Bot session — cheaper than stashing one in the
    scheduler context and avoids coupling the job to bot lifecycle.
    """
    from aiogram import Bot
    from aiogram.client.default import DefaultBotProperties
    from aiogram.client.session.aiohttp import AiohttpSession
    from aiogram.enums import ParseMode

    if not settings.telegram_bot_token:
        return

    proxy = settings.telegram_proxy_url or None
    session = AiohttpSession(proxy=proxy) if proxy else AiohttpSession()
    bot = Bot(
        token=settings.telegram_bot_token,
        session=session,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    try:
        await bot.send_message(tid, _USER_NOTIFICATION)
    except Exception as exc:  # noqa: BLE001
        logger.debug("trial_revert.notify_failed", tid=tid, error=str(exc))
    finally:
        try:
            await bot.session.close()
        except Exception:  # noqa: BLE001
            pass


async def run_once() -> dict[str, int]:
    """Scan for expired trials and revert them. Returns a summary dict.

    Safe to call ad-hoc from tests — builds its own engine/session
    factory, just like the other jobs in this package.
    """
    now = datetime.now(timezone.utc)
    summary = {"scanned": 0, "reverted": 0, "notified": 0, "errors": 0}

    settings = get_settings()
    engine = build_engine(settings.database_url)
    factory = build_session_factory(engine)
    redis = None
    try:
        redis = await redis_from_url(
            settings.redis_url, encoding="utf-8", decode_responses=True
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("trial_revert.redis_unreachable", error=str(exc))

    try:
        async with factory() as session:
            stmt = select(User).where(
                User.trial_expires_at.is_not(None),
                User.trial_expires_at < now,
                User.plan == UserPlan.enterprise,
            )
            users = list((await session.scalars(stmt)).all())
            summary["scanned"] = len(users)

            for user in users:
                try:
                    old_plan = (
                        user.plan.value
                        if isinstance(user.plan, UserPlan)
                        else str(user.plan)
                    )
                    user.plan = UserPlan.free
                    user.trial_expires_at = None
                    session.add(
                        SubscriptionEvent(
                            user_id=user.id,
                            event_type="trial_expired",
                            old_plan=old_plan,
                            new_plan="free",
                            event_metadata=None,
                        )
                    )
                    summary["reverted"] += 1
                    # Invalidate cache + notify — outside the DB write
                    # path so a failing Redis/bot doesn't roll back the
                    # plan downgrade.
                    if redis is not None and user.telegram_id is not None:
                        try:
                            await invalidate_plan_cache(redis, user.telegram_id)
                        except Exception as exc:  # noqa: BLE001
                            logger.debug(
                                "trial_revert.cache_invalidate_failed",
                                tid=user.telegram_id,
                                error=str(exc),
                            )
                    if user.telegram_id is not None:
                        await _notify_user(user.telegram_id, settings)
                        summary["notified"] += 1
                except Exception as exc:  # noqa: BLE001
                    summary["errors"] += 1
                    logger.warning(
                        "trial_revert.row_failed",
                        user_id=str(user.id),
                        error=str(exc),
                    )
            await session.commit()
    finally:
        if redis is not None:
            try:
                await redis.aclose()
            except Exception:  # noqa: BLE001
                pass
        await engine.dispose()

    if summary["reverted"] > 0:
        logger.info("trial_revert.completed", **summary)
    return summary


def register() -> None:
    """Register the trial-revert job on the global scheduler.

    Interval is 60s so the user-visible latency between expiry and
    downgrade notification is bounded at ~1 minute — "сразу при
    истечении" per product spec.
    """
    scheduler = get_scheduler()
    scheduler.add_job(
        run_once,
        trigger=IntervalTrigger(seconds=60),
        id=JOB_ID,
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )
    logger.info("trial_revert_registered", interval_s=60)
