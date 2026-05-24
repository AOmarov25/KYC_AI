import asyncio
from aiogram import Bot, Dispatcher
from aiogram.enums import ParseMode
from aiogram.client.default import DefaultBotProperties
from aiogram.fsm.storage.redis import RedisStorage
from redis.asyncio import from_url

from app.config import Config
from app.utils.logger import setup_logging
from app.database.db import init_db
from app.ui.i18n import validate_translations

from app import redis_client
from app.handlers import start, profile, admin, menu, service, notes, access_codes
from app.services import weekly_report
from app.services import scheduled_broadcast_runner

from app.middlewares.error import ErrorMiddleware
from app.middlewares.subscription import SubscriptionMiddleware
from app.middlewares.channel_subscription import ChannelSubscriptionMiddleware
from app.middlewares.admin import AdminMiddleware
from app.middlewares.rate_limit import RateLimitMiddleware
from app.middlewares.closed_test import ClosedTestMiddleware


async def main():
    setup_logging()
    Config.validate()
    validate_translations()
    await init_db()

    redis = from_url(Config.REDIS_URL)
    redis_client.redis = redis
    storage = RedisStorage(redis, state_ttl=1800, data_ttl=1800)

    bot = Bot(
        token=Config.BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )

    dp = Dispatcher(storage=storage)

    dp.update.middleware(ErrorMiddleware(bot))
    dp.update.middleware(ClosedTestMiddleware())
    dp.update.middleware(SubscriptionMiddleware())
    dp.update.middleware(ChannelSubscriptionMiddleware(bot))
    dp.update.middleware(RateLimitMiddleware(message_limit=0.7, callback_limit=0.3))

    dp.include_router(start.router)
    dp.include_router(profile.router)
    admin.router.message.middleware(AdminMiddleware())
    admin.router.callback_query.middleware(AdminMiddleware())
    dp.include_router(admin.router)
    dp.include_router(access_codes.router)
    dp.include_router(service.router)
    dp.include_router(notes.router)
    dp.include_router(menu.router)

    # Уведомление админам при старте
    for admin_id in Config.ADMIN_IDS:
        try:
            await bot.send_message(admin_id, "✅ Бот запущен.")
        except Exception:
            pass

    asyncio.create_task(weekly_report.weekly_report_loop(bot))
    asyncio.create_task(scheduled_broadcast_runner.scheduled_broadcast_loop(bot))

    try:
        await dp.start_polling(bot)
    finally:
        await bot.session.close()
        await redis.close()
