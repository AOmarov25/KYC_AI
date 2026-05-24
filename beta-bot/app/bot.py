from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from aiogram import BaseMiddleware, Bot, Dispatcher, Router
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ChatMemberStatus
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    Update,
)
from aiohttp import web

from app.config import Settings
from app.db import Database
from app.kyc_api import KycApiClient

logger = logging.getLogger(__name__)

CHECK_SUB_CB = 'check_sub'
STATS_INTERVAL_SECONDS = 3600


class AppContext:
    def __init__(self, settings: Settings, db: Database, kyc: KycApiClient):
        self.settings = settings
        self.db = db
        self.kyc = kyc


router = Router()


class ContextMiddleware(BaseMiddleware):
    def __init__(self, ctx: AppContext):
        super().__init__()
        self._ctx = ctx

    async def __call__(self, handler, event, data):
        data['ctx'] = self._ctx
        return await handler(event, data)


def _is_subscribed(status: str) -> bool:
    return status in {ChatMemberStatus.MEMBER, ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.CREATOR}


def _subscribe_keyboard(channel_url: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text='📢 Подписаться на канал', url=channel_url)],
            [InlineKeyboardButton(text='✅ Проверить подписку', callback_data=CHECK_SUB_CB)],
        ]
    )


async def _notify_admins(bot: Bot, settings: Settings, text: str) -> None:
    for admin_id in settings.admin_ids:
        try:
            await bot.send_message(admin_id, text)
        except Exception as exc:  # noqa: BLE001
            logger.warning('Failed to send admin notification to %s: %s', admin_id, exc)


async def _issue_code(
    bot: Bot,
    ctx: AppContext,
    tid: int,
    username: str | None,
    first_name: str | None,
    last_name: str | None,
    source: str,
) -> tuple[bool, str | None]:
    pending_ref = await ctx.db.get_pending_referral(tid)
    code_payload = await ctx.kyc.create_code(referral_code=pending_ref)
    await ctx.db.save_issued_code(
        tid=tid,
        code=code_payload.code,
        code_id=code_payload.code_id,
        max_uses=code_payload.max_uses,
        expires_at=code_payload.expires_at,
        source=source,
    )
    ref_line = ''
    if pending_ref:
        ref_line = (
            f'\nРеферальный код учтён: `{pending_ref}`. '
            'Бонусы активируются после активации в основном боте.'
        )
    text = (
        f'Ваш код: `{code_payload.code}`\n'
        f'Срок действия: {code_payload.expires_at}\n'
        f'Бот: {ctx.settings.main_bot_url}'
        f'{ref_line}'
    )
    try:
        await bot.send_message(tid, text, parse_mode='Markdown')
        return True, None
    except (TelegramForbiddenError, TelegramBadRequest) as exc:
        await ctx.db.save_dm_failure(tid, username, first_name, last_name, str(exc))
        return False, str(exc)


async def _check_and_issue(
    bot: Bot,
    ctx: AppContext,
    tid: int,
    username: str | None,
    first_name: str | None,
    last_name: str | None,
    source: str,
) -> str:
    """Returns a status string describing what happened: 'already' | 'issued' | 'not_subscribed' | 'send_failed'."""
    existing = await ctx.db.get_issued_code(tid)
    if existing is not None:
        return 'already'

    try:
        member = await bot.get_chat_member(ctx.settings.channel_id, tid)
    except (TelegramBadRequest, TelegramForbiddenError) as exc:
        logger.warning('get_chat_member failed for tid=%s: %s', tid, exc)
        return 'not_subscribed'

    if not _is_subscribed(member.status):
        return 'not_subscribed'

    sent, _err = await _issue_code(bot, ctx, tid, username, first_name, last_name, source)
    return 'issued' if sent else 'send_failed'


def _extract_start_payload(text: str | None) -> str:
    """Pull the deep-link payload from ``/start <payload>``."""
    if not text:
        return ''
    parts = text.split(maxsplit=1)
    return parts[1].strip() if len(parts) > 1 else ''


async def _try_capture_referral(
    bot: Bot, ctx: AppContext, tid: int, code: str
) -> str:
    """Validate and store a user-supplied referral code.

    Returns one of ``accepted`` / ``unknown`` / ``unavailable`` so the
    caller can render an appropriate Telegram message. Validation
    failures (network, 5xx) collapse to ``unavailable`` and the code
    is NOT stored — better to ask the user to retry than to ship a
    bogus code through to the mint API.
    """
    clean = code.strip().upper()
    if not clean:
        return 'unknown'
    try:
        exists = await ctx.kyc.validate_referral(clean)
    except Exception as exc:  # noqa: BLE001
        logger.warning('validate_referral failed: %s', exc)
        return 'unavailable'
    if not exists:
        return 'unknown'
    await ctx.db.upsert_pending_referral(tid, clean, validated=True)
    return 'accepted'


@router.message(Command('ref'))
async def on_ref(message: Message, bot: Bot, ctx: AppContext) -> None:
    """Stash a referral code for the upcoming access-code mint.

    The code is validated against the main bot before being persisted
    so the user gets immediate feedback if they typed it wrong.
    """
    if message.from_user is None:
        return
    user = message.from_user
    is_admin = user.id in ctx.settings.admin_ids
    await ctx.db.upsert_user(user.id, user.username, user.first_name, user.last_name, is_admin)

    payload = _extract_start_payload(message.text)
    if not payload:
        await message.answer('Формат: `/ref КОД`', parse_mode='Markdown')
        return

    outcome = await _try_capture_referral(bot, ctx, user.id, payload)
    if outcome == 'accepted':
        await message.answer(
            f'Реферальный код `{payload.strip().upper()}` принят. '
            'Теперь подпишись на канал и нажми /start, чтобы получить код доступа.',
            parse_mode='Markdown',
        )
    elif outcome == 'unknown':
        await message.answer('Код не найден. Проверь и пришли ещё раз.')
    else:
        await message.answer('Сервис проверки временно недоступен, попробуй чуть позже.')


@router.message(Command('start'))
async def on_start(message: Message, bot: Bot, ctx: AppContext) -> None:
    if message.from_user is None:
        return
    user = message.from_user
    is_admin = user.id in ctx.settings.admin_ids
    await ctx.db.upsert_user(user.id, user.username, user.first_name, user.last_name, is_admin)

    # Deep-link payload: /start ref_XXXXX. Captured before any other
    # branching so admins get the same opportunity to seed test refs.
    payload = _extract_start_payload(message.text)
    if payload.startswith('ref_'):
        outcome = await _try_capture_referral(bot, ctx, user.id, payload[4:])
        if outcome == 'unknown':
            await message.answer('Реферальный код не найден, продолжаю без него.')
        elif outcome == 'unavailable':
            await message.answer('Сервис проверки реф-кода недоступен, продолжаю без него.')
        # accepted → silently continue; the issued-code DM will mention it.

    if is_admin:
        await message.answer(
            'Вы в списке админов. Раз в час сюда придёт сводка по выданным кодам '
            '(только если за последний час было хотя бы одно).'
        )
        return

    status = await _check_and_issue(
        bot, ctx, user.id, user.username, user.first_name, user.last_name, source='user_start'
    )
    if status == 'already':
        await message.answer('Код вам уже выдавался ранее. Повторная выдача недоступна.')
    elif status == 'issued':
        pass
    elif status == 'send_failed':
        await message.answer('Не удалось отправить код в личные сообщения. Откройте чат с ботом и повторите.')
    else:
        await message.answer(
            'Чтобы получить код, подпишитесь на канал и нажмите «Проверить подписку».',
            reply_markup=_subscribe_keyboard(ctx.settings.channel_url),
        )


@router.callback_query(lambda c: c.data == CHECK_SUB_CB)
async def on_check_sub(callback: CallbackQuery, bot: Bot, ctx: AppContext) -> None:
    user = callback.from_user
    if user is None:
        await callback.answer()
        return
    is_admin = user.id in ctx.settings.admin_ids
    await ctx.db.upsert_user(user.id, user.username, user.first_name, user.last_name, is_admin)

    status = await _check_and_issue(
        bot, ctx, user.id, user.username, user.first_name, user.last_name, source='check_sub_button'
    )

    if status == 'already':
        await callback.answer('Код уже выдавался ранее.', show_alert=True)
        if callback.message is not None:
            try:
                await callback.message.edit_text('Код вам уже выдавался ранее. Повторная выдача недоступна.')
            except TelegramBadRequest:
                pass
    elif status == 'issued':
        await callback.answer()
        if callback.message is not None:
            try:
                await callback.message.delete()
            except TelegramBadRequest:
                pass
    elif status == 'send_failed':
        await callback.answer('Не удалось отправить код в личку.', show_alert=True)
    else:
        await callback.answer('Подписка не найдена. Подпишитесь и нажмите ещё раз.', show_alert=True)


async def _stats_loop(bot: Bot, ctx: AppContext) -> None:
    logger.info('Stats loop started, interval=%ss', STATS_INTERVAL_SECONDS)
    while True:
        try:
            await asyncio.sleep(STATS_INTERVAL_SECONDS)
            since = await ctx.db.now_utc() - timedelta(seconds=STATS_INTERVAL_SECONDS)
            count = await ctx.db.count_codes_issued_since(since)
            if count <= 0:
                continue
            text = f'За последний час выдано кодов: {count}.'
            await _notify_admins(bot, ctx.settings, text)
        except asyncio.CancelledError:
            logger.info('Stats loop cancelled')
            raise
        except Exception:  # noqa: BLE001
            logger.exception('Stats loop iteration failed')


async def create_app(settings: Settings) -> web.Application:
    db = Database(settings.database_url)
    await db.connect()

    session = AiohttpSession(proxy=settings.telegram_proxy_url) if settings.telegram_proxy_url else None
    bot = Bot(token=settings.bot_token, session=session) if session else Bot(token=settings.bot_token)
    dp = Dispatcher()

    ctx = AppContext(
        settings=settings,
        db=db,
        kyc=KycApiClient(
            base_url=settings.kyc_api_base,
            secret=settings.kyc_secret,
            max_uses=settings.kyc_code_max_uses,
            days=settings.kyc_code_days,
            proxy_url=settings.telegram_proxy_url,
        ),
    )

    dp.update.middleware(ContextMiddleware(ctx))
    dp.include_router(router)

    async def webhook_handler(request: web.Request) -> web.Response:
        data = await request.json()
        update = Update.model_validate(data)
        await dp.feed_update(bot, update)
        return web.Response(text='ok')

    async def on_startup(app: web.Application) -> None:
        webhook_url = f'{settings.webhook_base_url}{settings.webhook_path}'
        await bot.set_webhook(webhook_url, allowed_updates=['message', 'callback_query'])
        app['stats_task'] = asyncio.create_task(_stats_loop(bot, ctx))

    async def on_shutdown(app: web.Application) -> None:
        task = app.get('stats_task')
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        await bot.delete_webhook(drop_pending_updates=False)
        await db.close()
        await bot.session.close()

    app = web.Application()
    app.router.add_post(settings.webhook_path, webhook_handler)
    app.on_startup.append(on_startup)
    app.on_shutdown.append(on_shutdown)
    return app
