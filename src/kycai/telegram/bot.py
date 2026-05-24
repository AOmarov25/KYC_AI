"""Telegram bot entrypoint and dispatcher wiring."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any

import structlog
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import Update
from redis.asyncio import from_url as redis_from_url

from kycai.config import Settings, get_settings
from kycai.db.session import build_engine, build_session_factory
from kycai.jobs.scheduler import (
    register_all_jobs,
    shutdown_scheduler,
    start_scheduler,
)
from kycai.observability.logging import configure_logging
from kycai.observability.metrics import set_telegram_polling_lag_ms
from kycai.rag.store import RagStore
from kycai.telegram.admin_commands import create_admin_router
from kycai.telegram.ai_commands import create_ai_commands_router
from kycai.telegram.feedback import create_feedback_router
from kycai.telegram.handlers import create_main_router
from kycai.telegram.info_commands import create_info_router
from kycai.telegram.chat_commands import create_chat_router
from kycai.telegram.cloud_commands import create_cloud_router
from kycai.telegram.context_commands import create_context_router
from kycai.telegram.integrations_commands import (
    create_integrations_router,
)
from kycai.telegram.media_commands import create_media_router
from kycai.telegram.memory_commands import create_memory_router
from kycai.telegram.micro_commands import create_micro_router
from kycai.telegram.project_commands import create_project_router
from kycai.telegram.research_commands import create_research_router
from kycai.telegram.conflict_commands import create_conflict_router
from kycai.telegram.note_commands import create_note_router
from kycai.telegram.onion_commands import create_onion_router
from kycai.telegram.middleware import (
    AccessMiddleware,
    ObservabilityMiddleware,
    RateLimitMiddleware,
)
from kycai.telegram.onboarding import create_onboarding_router
from kycai.telegram.referral_commands import create_referral_router
from kycai.telegram.session_commands import create_session_commands_router
from kycai.telegram.subscription import create_subscription_router
from kycai.telegram.commerce_commands import create_commerce_router
from kycai.telegram.zeroclaw_commands import create_zeroclaw_router


def _start_metrics_http_server(settings: Settings) -> None:
    if not settings.telegram_metrics_enabled:
        return
    try:
        from prometheus_client import start_http_server

        start_http_server(settings.telegram_metrics_port, addr=settings.telegram_metrics_host)
    except Exception as exc:  # pragma: no cover
        structlog.get_logger(__name__).warning(
            "telegram_metrics_http_server_failed", error=str(exc)
        )


def create_bot(settings: Settings) -> Bot:
    # Optional outbound HTTP/SOCKS proxy for environments where
    # api.telegram.org is not directly reachable (geo-blocked networks).
    # aiogram 3.x AiohttpSession supports proxy= via aiohttp_socks
    # (http/socks4/socks5). Mihomo mixed-port accepts both HTTP and SOCKS5.
    from aiogram.client.session.aiohttp import AiohttpSession

    proxy_url = settings.telegram_proxy_url or None
    session = AiohttpSession(proxy=proxy_url) if proxy_url else AiohttpSession()
    return Bot(
        token=settings.telegram_bot_token,
        session=session,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )


def create_dispatcher(settings: Settings, session_factory, redis) -> Dispatcher:
    # FSM state in Redis so a bot restart doesn't drop users
    # mid-flow (e.g. /research clarifying loop, /chat invite ack).
    # Phase F.7 — observed users dropped from clarifying after a
    # docker recreate, with their next message routed to the
    # generic chat handler instead of on_clarify_answer.
    from aiogram.fsm.storage.base import DefaultKeyBuilder
    from aiogram.fsm.storage.redis import RedisStorage

    fsm_storage = RedisStorage(
        redis=redis,
        key_builder=DefaultKeyBuilder(prefix="aiogram:fsm"),
    )
    dp = Dispatcher(storage=fsm_storage)

    dp["settings"] = settings
    dp["session_factory"] = session_factory
    dp["redis"] = redis
    dp["rag_store"] = RagStore()

    # aiogram's dp.update.middleware() expects an INSTANCE; when used as a
    # @decorator on a class, the class itself gets registered and aiogram
    # calls it with (handler, event, data) which Python interprets as
    # class construction with three positional args → "takes no arguments".
    class PollingLagMiddleware:
        async def __call__(self, handler, event: Update, data: dict[str, Any]):
            ts = getattr(event, "message", None)
            dt = getattr(ts, "date", None)
            if isinstance(dt, datetime):
                lag_ms = (
                    datetime.now(timezone.utc) - dt.replace(tzinfo=timezone.utc)
                ).total_seconds() * 1000
                set_telegram_polling_lag_ms(max(0.0, lag_ms))
            return await handler(event, data)

    dp.update.middleware(PollingLagMiddleware())
    dp.update.middleware(ObservabilityMiddleware())
    dp.message.middleware(AccessMiddleware(settings, session_factory, redis))
    dp.message.middleware(RateLimitMiddleware(session_factory, redis))

    dp.include_router(create_admin_router(settings))
    dp.include_router(create_ai_commands_router())
    dp.include_router(create_session_commands_router())
    dp.include_router(create_onboarding_router())
    dp.include_router(create_zeroclaw_router())
    dp.include_router(create_feedback_router())
    dp.include_router(create_referral_router())
    dp.include_router(create_subscription_router())
    dp.include_router(create_commerce_router())
    dp.include_router(create_info_router())
    # Obsidian vault — `/note` subcommands, registered before media/main so the
    # Command filter wins over the unfiltered text handler.
    dp.include_router(create_note_router())
    # Phase 12 — `/cloud` per-user encrypted Nextcloud workspace
    # (enterprise / admin tiers). Registered before the media handler
    # so a `/cloud get foo.docx` reply that itself sends a document
    # doesn't get re-claimed by the F.document filter.
    dp.include_router(create_cloud_router())
    # Phase 13 — `/micro` per-user microsandbox VPS-lite (enterprise /
    # admin tiers).
    dp.include_router(create_micro_router())
    # Phase 14 — `/research` multi-step research workflow (pro+).
    dp.include_router(create_research_router())
    # Phase 15 — `/memory` user-editable preferences blob.
    dp.include_router(create_memory_router())
    # Phase 16 — `/chat` and `/chats` multi-thread conversations.
    dp.include_router(create_chat_router())
    # Phase 17 — `/project` and `/projects` folders that scope chats.
    dp.include_router(create_project_router())
    # Phase 18 — `/context` per-chat / per-project context prompt.
    dp.include_router(create_context_router())
    # Phase I2 — cloud-integrations OAuth (Drive / Dropbox / OneDrive /
    # Box / GitHub / Slack).  Registered unconditionally — every
    # handler does its own runtime check against
    # `settings.cloud_integrations_enabled` so flipping the flag
    # doesn't require a bot restart.
    dp.include_router(create_integrations_router(settings))
    # Phase 8C — conflict-resolution callbacks (conflict:overwrite|accept|edit).
    dp.include_router(create_conflict_router())
    # Phase 27 — `/onionKyc` darknet OSINT pipeline (enterprise / admin).
    # Registered before media/main so /onionKyc commands win over the
    # unfiltered text fallback handler.
    dp.include_router(create_onion_router())
    # Media handlers (documents, photos, voice) claim F.document / F.photo /
    # F.voice before the unfiltered main text fallback.
    dp.include_router(create_media_router())
    dp.include_router(create_main_router())

    return dp


def resolve_allowed_updates(settings: Settings, dispatcher: Dispatcher) -> list[str]:
    if settings.telegram_webhook_allowed_updates:
        return settings.telegram_webhook_allowed_updates
    return dispatcher.resolve_used_update_types()


async def _build_runtime(settings: Settings):
    """Construct the (bot, dispatcher, engine, redis) quartet shared by
    both the polling and webhook entrypoints."""
    engine = build_engine(settings.database_url)
    session_factory = build_session_factory(engine)
    redis = await redis_from_url(settings.redis_url, encoding="utf-8", decode_responses=True)
    bot = create_bot(settings)
    dp = create_dispatcher(settings, session_factory, redis)

    # Expose redis to the sandbox layer (contextvars-scoped) and to the
    # reaper job factory. The sandbox uses this to update last-used
    # timestamps on every exec; the reaper pulls fresh on each tick.
    global _SHARED_REDIS
    _SHARED_REDIS = redis
    try:
        from kycai.sandbox.session import set_sandbox_redis

        set_sandbox_redis(redis)
    except Exception:  # pragma: no cover - defensive
        pass

    return bot, dp, engine, redis


# Populated by _build_runtime; consumed by kycai.jobs.sandbox_reaper.
_SHARED_REDIS: Any = None


def _shared_redis_factory() -> Any:
    return _SHARED_REDIS


async def run_polling() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)
    log = structlog.get_logger(__name__)

    if settings.telegram_mode != "polling":
        log.info("telegram_polling_disabled", mode=settings.telegram_mode)
        return

    if not settings.telegram_bot_token:
        logging.error("TELEGRAM_BOT_TOKEN is not set — cannot start polling")
        return

    _start_metrics_http_server(settings)

    bot, dp, engine, redis = await _build_runtime(settings)

    # Background jobs (Phase 9A). Failure to start the scheduler must not
    # prevent the bot from polling — log and continue.
    try:
        await start_scheduler()
        register_all_jobs()
    except Exception as exc:
        log.warning("scheduler_start_failed", error=str(exc))

    log.info("telegram polling started")
    try:
        await dp.start_polling(
            bot,
            allowed_updates=["message"],
            handle_signals=True,
            close_bot_session=True,
        )
    finally:
        try:
            await shutdown_scheduler()
        except Exception as exc:
            log.warning("scheduler_shutdown_failed", error=str(exc))
        await engine.dispose()
        await redis.aclose()
        await bot.session.close()
        log.info("telegram polling stopped")


async def run_webhook() -> None:
    """aiohttp-based webhook entrypoint.

    Telegram delivers updates via HTTPS POST to
    ``{TELEGRAM_WEBHOOK_URL}{TELEGRAM_WEBHOOK_PATH}``. The HTTPS
    termination is provided externally (Cloudflare Tunnel →
    ``10.42.53.183:{listen_port}``); inside the container we listen on
    plain HTTP. ``TELEGRAM_WEBHOOK_SECRET`` is forwarded as the
    ``X-Telegram-Bot-Api-Secret-Token`` header on every request and
    validated by aiogram's ``SimpleRequestHandler``.

    Why aiohttp instead of FastAPI: the production aiogram idiom ships
    a ready-made handler + application wiring (`setup_application`)
    that manages dispatcher lifespan, graceful shutdown, and route
    registration. FastAPI would duplicate that for zero gain.
    """
    from aiohttp import web
    from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application

    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)
    log = structlog.get_logger(__name__)

    if settings.telegram_mode != "webhook":
        log.info("telegram_webhook_disabled", mode=settings.telegram_mode)
        return

    if not settings.telegram_bot_token:
        logging.error("TELEGRAM_BOT_TOKEN is not set — cannot start webhook")
        return

    if not settings.telegram_webhook_url or not settings.telegram_webhook_secret:
        logging.error(
            "TELEGRAM_WEBHOOK_URL and TELEGRAM_WEBHOOK_SECRET must both be set"
        )
        return

    _start_metrics_http_server(settings)

    bot, dp, engine, redis = await _build_runtime(settings)

    try:
        await start_scheduler()
        register_all_jobs()
    except Exception as exc:
        log.warning("scheduler_start_failed", error=str(exc))

    webhook_url = (
        settings.telegram_webhook_url.rstrip("/") + settings.telegram_webhook_path
    )
    allowed = resolve_allowed_updates(settings, dp)

    async def _on_startup(app: web.Application) -> None:
        try:
            info = await bot.get_webhook_info()
            needs_set = (
                info.url != webhook_url
                or info.pending_update_count > 0
                and settings.telegram_webhook_drop_pending_updates
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("webhook.get_info_failed", error=str(exc))
            needs_set = True

        if needs_set:
            await bot.set_webhook(
                url=webhook_url,
                secret_token=settings.telegram_webhook_secret,
                allowed_updates=allowed,
                drop_pending_updates=settings.telegram_webhook_drop_pending_updates,
            )
            log.info(
                "webhook.set",
                url=webhook_url,
                allowed=allowed,
                drop_pending=settings.telegram_webhook_drop_pending_updates,
            )
        else:
            log.info("webhook.already_configured", url=webhook_url)

    async def _on_cleanup(app: web.Application) -> None:
        # DO NOT delete the webhook on shutdown — Telegram keeps retrying
        # to the last-known URL, so the queue drains naturally when the
        # bot comes back. Deleting it would require re-setting on every
        # restart and risks a race with pending updates.
        try:
            await shutdown_scheduler()
        except Exception as exc:
            log.warning("scheduler_shutdown_failed", error=str(exc))
        await engine.dispose()
        await redis.aclose()
        await bot.session.close()
        log.info("webhook.cleanup.done")

    app = web.Application()
    SimpleRequestHandler(
        dispatcher=dp,
        bot=bot,
        secret_token=settings.telegram_webhook_secret,
    ).register(app, path=settings.telegram_webhook_path)
    setup_application(app, dp, bot=bot)
    app.on_startup.append(_on_startup)
    app.on_cleanup.append(_on_cleanup)

    log.info(
        "telegram webhook starting",
        listen_host=settings.telegram_webhook_listen_host,
        listen_port=settings.telegram_webhook_listen_port,
        webhook_url=webhook_url,
    )
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(
        runner,
        host=settings.telegram_webhook_listen_host,
        port=settings.telegram_webhook_listen_port,
    )
    await site.start()
    try:
        # Run until cancelled (SIGTERM from docker stop).
        await asyncio.Event().wait()
    finally:
        await runner.cleanup()
        log.info("telegram webhook stopped")


def main() -> None:
    settings = get_settings()
    if settings.telegram_mode == "webhook":
        asyncio.run(run_webhook())
    else:
        asyncio.run(run_polling())


if __name__ == "__main__":
    main()
