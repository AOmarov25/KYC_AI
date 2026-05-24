"""Commerce bot commands — /subscribe + payment flow (Phase 12).

Distinct from :mod:`kycai.telegram.subscription`, which handles the
legacy Telegram-Stars (``XTR`` currency) path. This module implements
the USDT-over-webhook flow described in the Phase 12 brief:

    1. /subscribe  — show tier selection (inline keyboard)
    2. User picks tier  — show payment method (USDT TRC20 / ERC20)
    3. User picks method — create invoice via BillingService, reply
                           with wallet address + invoice id

Both paths coexist. Long-term (Phase 13+) they should be unified into
a single /subscribe entry that presents all methods.
"""

from __future__ import annotations

import html
import logging
from typing import Any

import sqlalchemy as sa
from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from datetime import datetime, timezone

from kycai.api.api_keys import generate_api_key
from kycai.billing.service import BillingService
from kycai.config import get_settings
from kycai.config.plans import PLANS, DEFAULT_PLAN
from kycai.db.models import BillingInvoice, BillingPlan, UserApiKey
from kycai.db.queries import get_user_plan
from kycai.observability.metrics import (
    inc_api_key_created,
    inc_api_key_revoked,
    inc_invoice_created,
)
from kycai.profile.service import get_or_create_user
from kycai.rate_limit.limiter import get_usage

logger = logging.getLogger(__name__)


SUBSCRIBE_TEXT_RU = """\
💎 <b>Выбери тариф KycAI</b>

<b>Free</b> — базовый доступ
• 60 req/min, 1000 req/день к API
• 50 заметок, 64KB каждая

<b>Pro</b> — $30/мес ⭐
• 600 req/min, 20000 req/день
• 2000 заметок, 256KB каждая
• RAG поиск, wikilinks, история версий

<b>ZeroClaw</b> — $100/мес
• 6000 req/min, 200000 req/день
• 5000 заметок, 512KB каждая
• Все Pro функции + dedicated infra

<b>Enterprise</b> — кастом
• Безлимит, контракт по запросу

Выбери тариф:
"""

_TIER_KEYBOARD = InlineKeyboardMarkup(
    inline_keyboard=[
        [InlineKeyboardButton(text="💳 Pro — $30/мес", callback_data="subscribe:pro")],
        [
            InlineKeyboardButton(
                text="⚡ ZeroClaw — $100/мес", callback_data="subscribe:zeroclaw"
            )
        ],
        [
            InlineKeyboardButton(
                text="🏢 Enterprise (связаться)", callback_data="subscribe:enterprise"
            )
        ],
    ]
)


_PAYMENT_METHODS: tuple[tuple[str, str, str], ...] = (
    # (callback_method_token, button_label, network_for_webhook)
    ("usdt_trc20", "💵 USDT (TRC20)", "trc20"),
    ("usdt_erc20", "💵 USDT (ERC20)", "erc20"),
    ("btc", "₿ Bitcoin", "btc"),
    ("ltc", "Ł Litecoin", "ltc"),
    ("sol", "◎ Solana", "sol"),
    ("xrp", "✕ XRP", "xrp"),
    ("bnb", "🟡 BNB (BSC)", "bnb"),
)


def _method_keyboard_for(plan: str) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text=label, callback_data=f"pay:{plan}:{token}")]
        for token, label, _ in _PAYMENT_METHODS
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


_PLAN_LABEL_RU: dict[str, str] = {
    "free": "Free",
    "pro": "Pro ($30/мес)",
    "zeroclaw": "ZeroClaw ($100/мес)",
    "enterprise": "Enterprise",
}


def _format_limit(v: int | None) -> str:
    if v is None or v == 0:
        return "∞"
    if v == -1:
        return "∞"
    return f"{v:,}".replace(",", " ")


async def _list_user_api_keys_active(session: Any, user_id: Any) -> list[UserApiKey]:
    stmt = (
        sa.select(UserApiKey)
        .where(UserApiKey.user_id == user_id, UserApiKey.revoked_at.is_(None))
        .order_by(UserApiKey.created_at.desc())
    )
    result = await session.execute(stmt)
    return list(result.scalars().all())


async def _create_user_api_key(
    session: Any, user_id: Any, name: str, scopes: list[str] | None = None
) -> tuple[UserApiKey, str]:
    """Mint + persist a new API key. Returns (row, full_key_shown_once)."""
    full_key, prefix, digest = generate_api_key()
    row = UserApiKey(
        user_id=user_id,
        name=name,
        key_prefix=prefix,
        key_hash=digest,
        scopes=scopes or ["vault:read", "vault:write"],
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    inc_api_key_created(tier="bot")
    return row, full_key


async def _list_user_invoices(
    session: Any, user_id: Any, *, limit: int = 10
) -> list[BillingInvoice]:
    stmt = (
        sa.select(BillingInvoice)
        .where(BillingInvoice.user_id == user_id)
        .order_by(BillingInvoice.issued_at.desc())
        .limit(limit)
    )
    result = await session.execute(stmt)
    return list(result.scalars().all())


async def _revoke_api_key_by_prefix(
    session: Any, user_id: Any, prefix: str
) -> UserApiKey | None:
    """Mark the first active key matching prefix as revoked. Returns the row
    or None if nothing matched."""
    stmt = sa.select(UserApiKey).where(
        UserApiKey.user_id == user_id,
        UserApiKey.key_prefix == prefix,
        UserApiKey.revoked_at.is_(None),
    )
    row = (await session.execute(stmt)).scalar_one_or_none()
    if row is None:
        return None
    row.revoked_at = datetime.now(timezone.utc)
    await session.commit()
    inc_api_key_revoked()
    return row


def create_commerce_router() -> Router:
    router = Router(name="commerce")

    @router.message(Command("subscribe"))
    @router.message(Command("buy"))
    async def cmd_subscribe(message: Message) -> None:
        await message.answer(
            "💳 <b>Оплата временно отключена</b>\n\n"
            "Извините — сейчас приём платежей на паузе, тарифы и оформление "
            "подписок недоступны.\n\n"
            "Как только оплата вернётся, всё снова появится здесь.\n"
            "Спасибо за терпение! 🙏",
            parse_mode="HTML",
        )

    @router.message(Command("plan"))
    async def cmd_plan(
        message: Message,
        session_factory: Any,
        redis: Any,
    ) -> None:
        tid = message.from_user.id  # type: ignore[union-attr]

        async with session_factory() as session:
            plan_name = await get_user_plan(session, redis, tid)

        cfg = PLANS.get(plan_name, PLANS[DEFAULT_PLAN])
        vault_api = cfg.get("vault_api") or {}
        vault_cfg = cfg.get("vault") or {}

        usage = await get_usage(redis, tid)

        plan_label = _PLAN_LABEL_RU.get(plan_name, plan_name)

        text_plan = (
            f"📊 <b>Твой план: {plan_label}</b>\n\n"
            f"<b>Чат (Telegram)</b>\n"
            f"• {usage['rpm']}/{_format_limit(cfg.get('rpm'))} req/min\n"
            f"• {usage['rpd']}/{_format_limit(cfg.get('rpd'))} req/день\n"
            f"• {usage['tpd']}/{_format_limit(cfg.get('tpd'))} tokens/день\n\n"
            f"<b>Публичный API (/api/v1)</b>\n"
            f"• лимит {_format_limit(vault_api.get('rpm'))} req/min, "
            f"{_format_limit(vault_api.get('rpd'))} req/день, "
            f"{_format_limit(vault_api.get('tpd'))} tokens/день\n\n"
            f"<b>Vault</b>\n"
            f"• макс. заметок: {_format_limit(vault_cfg.get('max_notes'))}\n"
            f"• размер заметки: {_format_limit(vault_cfg.get('max_note_size_kb'))} KB\n"
            f"• версий на заметку: {_format_limit(vault_cfg.get('revisions_limit'))}\n\n"
            f"Обновить план: /subscribe"
        )
        await message.answer(text_plan, parse_mode="HTML")

    @router.message(Command("api_key"))
    async def cmd_api_key(
        message: Message,
        session_factory: Any,
    ) -> None:
        raw = (message.text or "").split(maxsplit=2)
        tid = message.from_user.id  # type: ignore[union-attr]

        if len(raw) < 2:
            await message.answer(
                "🔑 <b>Управление API ключами</b>\n\n"
                "Команды:\n"
                "• <code>/api_key list</code> — показать твои ключи\n"
                "• <code>/api_key new &lt;name&gt;</code> — создать новый\n"
                "• <code>/api_key revoke &lt;prefix&gt;</code> — отозвать ключ\n\n"
                "📖 Документация API: https://api.kycai.net/docs",
                parse_mode="HTML",
            )
            return

        sub = raw[1].lower()
        arg = raw[2] if len(raw) > 2 else ""

        async with session_factory() as session:
            user = await get_or_create_user(session, tid)

            if sub == "list":
                keys = await _list_user_api_keys_active(session, user.id)
                if not keys:
                    await message.answer(
                        "У тебя пока нет API ключей.\n"
                        "Создать: <code>/api_key new default</code>",
                        parse_mode="HTML",
                    )
                    return
                lines = [f"🔑 Твои ключи ({len(keys)}):\n"]
                for k in keys:
                    last = (
                        k.last_used_at.strftime("%Y-%m-%d")
                        if k.last_used_at
                        else "никогда"
                    )
                    lines.append(
                        f"• <code>{html.escape(k.key_prefix)}…</code> — "
                        f"{html.escape(k.name or '')} (использовался: {last})"
                    )
                lines.append("\n<code>/api_key new &lt;name&gt;</code> — создать ещё")
                await message.answer("\n".join(lines), parse_mode="HTML")
                return

            if sub == "new":
                name = arg or f"key-{datetime.now(timezone.utc).strftime('%Y%m%d')}"
                # Cap length to the DB limit (100 chars) defensively.
                name = name[:100]
                row, full_key = await _create_user_api_key(session, user.id, name)
                # ``name`` is user-controlled and goes into HTML; escape
                # before interpolation so a crafted name can't inject
                # <a href="…"> or other Telegram-legal tags. ``full_key``
                # is server-generated base64url and HTML-safe by shape,
                # but escape it too for defence in depth.
                safe_name = html.escape(name)
                safe_key = html.escape(full_key)
                text = (
                    f"✅ <b>Ключ создан: {safe_name}</b>\n\n"
                    f"<code>{safe_key}</code>\n\n"
                    f"⚠️ <b>Этот ключ показывается ТОЛЬКО ОДИН РАЗ.</b>\n"
                    f"Сохрани его сейчас — мы его больше не покажем.\n\n"
                    f"Использовать:\n"
                    f"<code>curl -H \"Authorization: Bearer {safe_key}\" "
                    f"https://api.kycai.net/api/v1/me</code>"
                )
                # NOTE: full_key is in the response body; logs must never
                # receive it. Do NOT logger.info(text) below.
                await message.answer(text, parse_mode="HTML")
                return

            if sub == "revoke":
                if not arg:
                    await message.answer(
                        "Укажи префикс ключа: <code>/api_key revoke ck_live_abcd</code>",
                        parse_mode="HTML",
                    )
                    return
                revoked = await _revoke_api_key_by_prefix(session, user.id, arg)
                if revoked is not None:
                    await message.answer(
                        f"✅ Ключ <code>{arg}…</code> отозван.",
                        parse_mode="HTML",
                    )
                else:
                    await message.answer(
                        f"❌ Активный ключ с префиксом <code>{arg}</code> не найден.",
                        parse_mode="HTML",
                    )
                return

            await message.answer(
                "Неизвестная подкоманда. /api_key — справка."
            )

    @router.message(Command("usage"))
    async def cmd_usage(
        message: Message,
        session_factory: Any,
        redis: Any,
    ) -> None:
        """Detailed consumption view — chat counters, vault counts, pointer
        to /plan for limits comparison and /billing_history for invoices."""
        tid = message.from_user.id  # type: ignore[union-attr]

        async with session_factory() as session:
            plan_name = await get_user_plan(session, redis, tid)

        usage = await get_usage(redis, tid)

        text = (
            f"📈 <b>Твоё потребление сейчас</b>\n\n"
            f"<b>Чат (Telegram)</b>\n"
            f"• {usage['rpm']} req за текущую минуту "
            f"(сбросится через {usage['rpm_ttl']} с)\n"
            f"• {usage['rpd']} req за текущий день "
            f"(сбросится через {usage['rpd_ttl']} с)\n"
            f"• {usage['tpd']} tokens за текущий день\n\n"
            f"План: <b>{_PLAN_LABEL_RU.get(plan_name, plan_name)}</b>\n"
            f"Сравнить с лимитами: /plan\n"
            f"История платежей: /billing_history"
        )
        await message.answer(text, parse_mode="HTML")

    @router.message(Command("billing_history"))
    async def cmd_billing_history(
        message: Message,
        session_factory: Any,
    ) -> None:
        tid = message.from_user.id  # type: ignore[union-attr]

        async with session_factory() as session:
            user = await get_or_create_user(session, tid)
            invoices = await _list_user_invoices(session, user.id, limit=10)

        if not invoices:
            await message.answer(
                "История платежей пуста.\nОформить подписку: /subscribe"
            )
            return

        status_icon = {
            "pending": "⏳",
            "paid": "✅",
            "expired": "❌",
            "cancelled": "🚫",
            "refunded": "↩️",
        }
        lines = ["📋 <b>История платежей</b> (последние 10):\n"]
        for inv in invoices:
            icon = status_icon.get(inv.status, "❔")
            amt = inv.amount_minor / 100.0
            date = inv.issued_at.strftime("%Y-%m-%d")
            lines.append(
                f"{icon} <code>{date}</code> · ${amt:.2f} {inv.currency} · "
                f"<code>{str(inv.id)[:8]}…</code> · {inv.status}"
            )
        await message.answer("\n".join(lines), parse_mode="HTML")

    @router.callback_query(F.data.startswith("subscribe:"))
    async def on_tier_choice(callback: CallbackQuery) -> None:
        plan = (callback.data or "").split(":", 1)[1]

        if plan == "enterprise":
            await callback.message.answer(  # type: ignore[union-attr]
                "📧 Для <b>Enterprise</b> тарифа напиши в этот чат свой use case — "
                "обсудим индивидуальные условия.",
                parse_mode="HTML",
            )
            await callback.answer()
            return

        if plan == "zeroclaw":
            # ZeroClaw selling path is scaffolded but the user_plan enum
            # doesn't support it yet (see migration 0013 docstring). Fall
            # back to contact-us until the enum is extended.
            await callback.message.answer(  # type: ignore[union-attr]
                "⚡ <b>ZeroClaw</b> подключается вручную. Напиши в этот чат — "
                "оформим счёт индивидуально.",
                parse_mode="HTML",
            )
            await callback.answer()
            return

        if plan != "pro":
            await callback.answer("Неизвестный тариф", show_alert=True)
            return

        await callback.message.answer(  # type: ignore[union-attr]
            f"💰 Выбери метод оплаты для <b>{plan.upper()}</b>:",
            parse_mode="HTML",
            reply_markup=_method_keyboard_for(plan),
        )
        await callback.answer()

    @router.callback_query(F.data.startswith("pay:"))
    async def on_payment_choice(
        callback: CallbackQuery,
        session_factory: Any,
    ) -> None:
        parts = (callback.data or "").split(":", 2)
        if len(parts) != 3:
            await callback.answer("Ошибка параметров", show_alert=True)
            return
        _, plan, method = parts
        tid = callback.from_user.id  # type: ignore[union-attr]

        settings = get_settings()
        if not settings.payments_usdt_enabled:
            await callback.message.answer(  # type: ignore[union-attr]
                "⏸ Оплата временно недоступна. Свяжись с поддержкой.",
            )
            await callback.answer()
            return

        method_spec = _resolve_method(method, settings)
        if method_spec is None:
            await callback.answer("Неизвестный метод оплаты", show_alert=True)
            return
        wallet, network_label, currency_label, network_token = method_spec

        if not wallet:
            logger.warning("payment_wallet_not_configured method=%s", method)
            await callback.message.answer(  # type: ignore[union-attr]
                "⚙️ Кошелёк для этой сети не настроен. Обратись к поддержке."
            )
            await callback.answer()
            return

        svc = BillingService()
        async with session_factory() as session:
            # Ensure user row exists (commerce commands always create-on-absent;
            # Session-1 guidance: buying implies account creation).
            await get_or_create_user(session, tid)

            plan_row = await session.scalar(
                sa.select(BillingPlan).where(
                    BillingPlan.code == plan, BillingPlan.active.is_(True)
                )
            )
            if plan_row is None:
                await callback.message.answer(  # type: ignore[union-attr]
                    f"⚙️ Тариф <b>{plan}</b> не настроен в каталоге. Обратись к поддержке.",
                    parse_mode="HTML",
                )
                await callback.answer()
                return

            inv = await svc.create_invoice(session, user_tid=tid, plan_code=plan)
            inc_invoice_created(plan=plan, method=method)

        amount_usd = inv.amount_minor / 100.0
        text = (
            f"💰 <b>Счёт создан</b>\n\n"
            f"Тариф: <b>{plan.upper()}</b>\n"
            f"Сумма: <b>${amount_usd:.2f} {currency_label}</b>\n"
            f"Сеть: <b>{network_label}</b>\n\n"
            f"<b>Отправь на адрес:</b>\n"
            f"<code>{wallet}</code>\n\n"
            f"После подтверждения в сети (обычно 1–5 минут) тариф обновится "
            f"автоматически и придёт уведомление.\n\n"
            f"ID счёта: <code>{inv.invoice_id}</code>"
        )

        qr_png: bytes | None = None
        if settings.payments_qr_enabled:
            try:
                from kycai.billing.qr import build_payment_uri, generate_payment_qr

                qr_payload = build_payment_uri(network_token, wallet)
                qr_png = generate_payment_qr(
                    qr_payload,
                    fill_color=settings.payments_qr_fill_color or "#000000",
                    back_color=settings.payments_qr_back_color or "#FFFFFF",
                )
            except Exception:  # noqa: BLE001 — QR is best-effort, never blocks
                logger.exception("payment_qr_generation_failed method=%s", method)
                qr_png = None

        if qr_png:
            photo = BufferedInputFile(qr_png, filename=f"pay-{inv.invoice_id}.png")
            await callback.message.answer_photo(  # type: ignore[union-attr]
                photo=photo, caption=text, parse_mode="HTML"
            )
        else:
            await callback.message.answer(text, parse_mode="HTML")  # type: ignore[union-attr]
        await callback.answer()

    return router


def _resolve_method(
    method: str,
    settings: Any,
) -> tuple[str, str, str, str] | None:
    """Map a callback `pay:<plan>:<method>` token to (wallet, network_label, currency_label, network_token).

    Returns None for unknown tokens.
    """
    spec = {
        "usdt_trc20": (
            settings.payments_usdt_trc20_wallet.strip(),
            "TRC20 (Tron)",
            "USDT",
            "trc20",
        ),
        "usdt_erc20": (
            settings.payments_usdt_erc20_wallet.strip(),
            "ERC20 (Ethereum)",
            "USDT",
            "erc20",
        ),
        "btc": (
            settings.payments_btc_wallet.strip(),
            "Bitcoin",
            "BTC (по курсу)",
            "btc",
        ),
        "ltc": (
            settings.payments_ltc_wallet.strip(),
            "Litecoin",
            "LTC (по курсу)",
            "ltc",
        ),
        "sol": (
            settings.payments_sol_wallet.strip(),
            "Solana",
            "SOL (по курсу)",
            "sol",
        ),
        "xrp": (
            settings.payments_xrp_wallet.strip(),
            "XRP Ledger",
            "XRP (по курсу)",
            "xrp",
        ),
        "bnb": (
            settings.payments_bnb_wallet.strip(),
            "BNB Smart Chain",
            "BNB (по курсу)",
            "bnb",
        ),
    }
    return spec.get(method)
