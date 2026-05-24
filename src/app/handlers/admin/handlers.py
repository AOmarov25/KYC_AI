import asyncio
import csv
import io
import json
import random
import string
from datetime import datetime, timezone
from aiogram import Router, F
from aiogram.types import (
    Message,
    CallbackQuery,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    BufferedInputFile,
)
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext

from app.config import Config
from app.services import admin_service
from app.services import broadcast_service
from app.services import analytics_service
from app.services import notifications
from app.database import db
from app import redis_client
from app.ui.i18n import t
from app.utils.datetime_format import format_datetime
from app.utils.fsm import is_cancel_phrase

from .states import AdminStates
from .helpers import get_lang
from .keyboards import (
    admin_main_keyboard,
    users_keyboard,
    cancel_keyboard,
    broadcast_choice_keyboard,
    broadcast_confirm_keyboard,
    user_card_keyboard,
    confirm_keyboard,
    history_back_keyboard,
    finance_back_keyboard,
    logs_back_keyboard,
    broadcast_run_control_keyboard,
    PAGE_SIZE,
    LOGS_LIMIT,
)

router = Router()


# ================= ENTRY =================

BROADCAST_MAX_LENGTH = 4096
ADMIN_AUTH_TTL = 3600


@router.message(Command("admin"))
async def admin_entry(message: Message, state: FSMContext):
    if not message.from_user or not admin_service.has_access(message.from_user.id):
        return

    lang = await get_lang(message.from_user.id)

    if Config.ADMIN_PASSWORD and redis_client.redis:
        key = f"admin:auth:{message.from_user.id}"
        try:
            if not await redis_client.redis.get(key):
                await state.set_state(AdminStates.admin_password)
                await message.answer(t(lang, "admin_enter_password"), reply_markup=cancel_keyboard(lang))
                return
        except Exception:
            pass

    await state.clear()
    await db.log_admin_action(message.from_user.id, "admin_login", None)
    await message.answer(
        t(lang, "admin_panel"),
        reply_markup=admin_main_keyboard(lang, message.from_user.id)
    )


@router.message(AdminStates.admin_password)
async def admin_password_check(message: Message, state: FSMContext):
    if not message.from_user or not admin_service.has_access(message.from_user.id):
        return
    lang = await get_lang(message.from_user.id)
    if is_cancel_phrase(message.text):
        await state.clear()
        return
    if message.text != Config.ADMIN_PASSWORD:
        await db.log_admin_action(message.from_user.id, "admin_login_failed", None)
        await message.answer(t(lang, "admin_password_wrong"))
        return

    if Config.ADMIN_2FA_ENABLED and redis_client.redis:
        code = "".join(random.choices(string.digits, k=6))
        try:
            await redis_client.redis.set(
                f"admin:2fa:{message.from_user.id}",
                code,
                ex=300,
            )
        except Exception:
            pass
        await state.set_state(AdminStates.admin_2fa)
        await message.answer(
            t(lang, "admin_2fa_sent").format(code=code),
            reply_markup=cancel_keyboard(lang),
        )
        return

    if redis_client.redis:
        try:
            await redis_client.redis.set(
                f"admin:auth:{message.from_user.id}",
                "1",
                ex=ADMIN_AUTH_TTL,
            )
        except Exception:
            pass
    await state.clear()
    await db.log_admin_action(message.from_user.id, "admin_login", None)
    await message.answer(
        t(lang, "admin_panel"),
        reply_markup=admin_main_keyboard(lang, message.from_user.id)
    )


@router.message(AdminStates.admin_2fa)
async def admin_2fa_check(message: Message, state: FSMContext):
    if not message.from_user or not admin_service.has_access(message.from_user.id):
        return
    lang = await get_lang(message.from_user.id)
    if is_cancel_phrase(message.text):
        await state.clear()
        await message.answer(t(lang, "admin_password_cancelled"))
        return
    if not redis_client.redis:
        await state.clear()
        await message.answer(t(lang, "admin_panel"), reply_markup=admin_main_keyboard(lang, message.from_user.id))
        return
    try:
        stored = await redis_client.redis.get(f"admin:2fa:{message.from_user.id}")
    except Exception:
        stored = None
    if not stored:
        await message.answer(t(lang, "admin_2fa_expired"))
        await state.clear()
        return
    code = stored.decode() if isinstance(stored, bytes) else stored
    if (message.text or "").strip() != code:
        await message.answer(t(lang, "admin_2fa_wrong"))
        return
    await redis_client.redis.delete(f"admin:2fa:{message.from_user.id}")
    await redis_client.redis.set(
        f"admin:auth:{message.from_user.id}",
        "1",
        ex=ADMIN_AUTH_TTL,
    )
    await state.clear()
    await db.log_admin_action(message.from_user.id, "admin_login", None)
    await message.answer(
        t(lang, "admin_panel"),
        reply_markup=admin_main_keyboard(lang, message.from_user.id)
    )


# ================= BACK =================

@router.callback_query(F.data == "admin:back")
async def admin_back(callback: CallbackQuery):
    lang = await get_lang(callback.from_user.id)
    await callback.message.edit_text(
        t(lang, "admin_panel"),
        reply_markup=admin_main_keyboard(lang, callback.from_user.id)
    )
    await callback.answer()


# ================= CANCEL FSM =================

@router.callback_query(F.data == "admin:cancel")
async def admin_cancel(callback: CallbackQuery, state: FSMContext):
    current = await state.get_state()
    await state.clear()
    lang = await get_lang(callback.from_user.id)
    if current and ("admin_password" in current or "admin_2fa" in current):
        await callback.message.edit_text(t(lang, "admin_password_cancelled"), reply_markup=None)
    else:
        await callback.message.edit_text(
            t(lang, "admin_panel"),
            reply_markup=admin_main_keyboard(lang, callback.from_user.id)
        )
    await callback.answer()


# ================= FILTER + PAGINATION =================

@router.callback_query(F.data.startswith("admin:filter:"))
async def filter_users(callback: CallbackQuery):
    if not admin_service.has_access(callback.from_user.id):
        return

    parts = callback.data.split(":")
    filter_type = parts[2]
    page = int(parts[3]) if len(parts) > 3 else 0
    if page < 0:
        page = 0

    total = await db.get_users_count_by_filter(filter_type)
    users = await db.get_users_by_filter(filter_type, limit=PAGE_SIZE, offset=page * PAGE_SIZE)
    lang = await get_lang(callback.from_user.id)

    if not users:
        await callback.answer(t(lang, "admin_no_users"), show_alert=True)
        return

    await callback.message.edit_text(
        t(lang, "admin_users") + f" ({page + 1}/{(total + PAGE_SIZE - 1) // PAGE_SIZE or 1})",
        reply_markup=users_keyboard(users, lang, filter_type, page, total)
    )
    await callback.answer()


# ================= CONFIRM + DO BAN / UNBAN / PREMIUM =================

@router.callback_query(F.data.startswith("admin:confirm_ban:"))
async def confirm_ban(callback: CallbackQuery):
    if not admin_service.is_admin(callback.from_user.id):
        return
    user_id = int(callback.data.split(":")[2])
    lang = await get_lang(callback.from_user.id)
    await callback.message.edit_text(
        t(lang, "admin_confirm_ban"),
        reply_markup=confirm_keyboard(user_id, "ban", lang)
    )
    await callback.answer()


@router.callback_query(F.data.startswith("admin:do_ban:"))
async def do_ban(callback: CallbackQuery):
    if not admin_service.is_admin(callback.from_user.id):
        return
    user_id = int(callback.data.split(":")[2])
    ok = await admin_service.ban_user(callback.from_user.id, user_id)
    lang = await get_lang(callback.from_user.id)
    await callback.answer(t(lang, "admin_user_banned") if ok else t(lang, "admin_error"), show_alert=True)
    if ok:
        user = await db.get_user(user_id)
        text = _user_card_text(user, user_id, lang)
        await callback.message.edit_text(text, reply_markup=user_card_keyboard(user_id, lang, callback.from_user.id))
    else:
        await callback.message.edit_text(
            t(lang, "admin_panel"),
            reply_markup=admin_main_keyboard(lang, callback.from_user.id)
        )


@router.callback_query(F.data.startswith("admin:confirm_unban:"))
async def confirm_unban(callback: CallbackQuery):
    if not admin_service.is_admin(callback.from_user.id):
        return
    user_id = int(callback.data.split(":")[2])
    lang = await get_lang(callback.from_user.id)
    await callback.message.edit_text(
        t(lang, "admin_confirm_unban"),
        reply_markup=confirm_keyboard(user_id, "unban", lang)
    )
    await callback.answer()


@router.callback_query(F.data.startswith("admin:do_unban:"))
async def do_unban(callback: CallbackQuery):
    if not admin_service.is_admin(callback.from_user.id):
        return
    user_id = int(callback.data.split(":")[2])
    ok = await admin_service.unban_user(callback.from_user.id, user_id)
    lang = await get_lang(callback.from_user.id)
    await callback.answer(t(lang, "admin_user_unbanned") if ok else t(lang, "admin_error"), show_alert=True)
    if ok:
        user = await db.get_user(user_id)
        text = _user_card_text(user, user_id, lang)
        await callback.message.edit_text(text, reply_markup=user_card_keyboard(user_id, lang, callback.from_user.id))
    else:
        await callback.message.edit_text(
            t(lang, "admin_panel"),
            reply_markup=admin_main_keyboard(lang, callback.from_user.id)
        )


@router.callback_query(F.data.startswith("admin:confirm_premium:"))
async def confirm_premium(callback: CallbackQuery):
    if not admin_service.is_admin(callback.from_user.id):
        return
    user_id = int(callback.data.split(":")[2])
    lang = await get_lang(callback.from_user.id)
    await callback.message.edit_text(
        t(lang, "admin_confirm_premium"),
        reply_markup=confirm_keyboard(user_id, "premium", lang)
    )
    await callback.answer()


@router.callback_query(F.data.startswith("admin:do_premium:"))
async def do_premium(callback: CallbackQuery):
    if not admin_service.is_admin(callback.from_user.id):
        return
    user_id = int(callback.data.split(":")[2])
    ok = await admin_service.grant_premium(callback.from_user.id, user_id, days=30)
    lang = await get_lang(callback.from_user.id)
    await callback.answer(t(lang, "admin_premium_granted") if ok else t(lang, "admin_error"), show_alert=True)
    if ok:
        user = await db.get_user(user_id)
        text = _user_card_text(user, user_id, lang)
        await callback.message.edit_text(text, reply_markup=user_card_keyboard(user_id, lang, callback.from_user.id))
    else:
        await callback.message.edit_text(
            t(lang, "admin_panel"),
            reply_markup=admin_main_keyboard(lang, callback.from_user.id)
        )


def _user_card_text(user: dict | None, user_id: int, lang: str) -> str:
    if not user:
        return ""
    return (
        f"ID: {user['id']}\n"
        f"@{user.get('username','-')}\n"
        f"{t(lang,'admin_balance')}: {user['balance']}\n"
        f"{t(lang,'admin_subscription')}: {user['subscription']}\n"
        f"{t(lang,'admin_banned')}: {user['banned']}"
    )


# ================= OPEN USER =================

@router.callback_query(F.data.startswith("admin:user:"))
async def open_user(callback: CallbackQuery):
    if not admin_service.has_access(callback.from_user.id):
        return

    user_id = int(callback.data.split(":")[2])
    user = await db.get_user(user_id)

    if not user:
        await callback.answer(t(await get_lang(callback.from_user.id), "admin_user_not_found"), show_alert=True)
        return

    lang = await get_lang(callback.from_user.id)

    text = _user_card_text(user, user_id, lang)
    await callback.message.edit_text(
        text,
        reply_markup=user_card_keyboard(user_id, lang, callback.from_user.id)
    )
    await callback.answer()


# ================= TRANSACTION HISTORY =================

@router.callback_query(F.data.startswith("admin:history:"))
async def show_history(callback: CallbackQuery):
    if not admin_service.has_access(callback.from_user.id):
        return

    user_id = int(callback.data.split(":")[2])
    transactions = await db.get_user_transactions(user_id)

    lang = await get_lang(callback.from_user.id)

    if not transactions:
        await callback.answer(t(lang, "admin_no_transactions"), show_alert=True)
        return

    text = f"<b>{t(lang, 'admin_history_title')}</b>\n\n"
    for tx in transactions:
        dt = format_datetime(tx.get("created_at"), None, lang)
        text += f"{dt} | {tx.get('type', '-')} | {tx['amount']}\n"

    await callback.message.edit_text(
        text,
        reply_markup=history_back_keyboard(user_id, lang)
    )

    await callback.answer()


# ================= FINANCIAL STATS =================

@router.callback_query(F.data == "admin:finance")
async def show_finance(callback: CallbackQuery):
    if not admin_service.is_admin(callback.from_user.id):
        return

    stats = await db.get_financial_stats()
    lang = await get_lang(callback.from_user.id)

    text = (
        f"<b>{t(lang, 'admin_finance_title')}</b>\n\n"
        f"{t(lang, 'admin_finance_today')}:\n"
        f"{t(lang, 'admin_finance_turnover')}: {stats['today_turnover']}\n"
        f"{t(lang, 'admin_finance_deposits')}: {stats.get('today_deposits', 0)}\n"
        f"{t(lang, 'admin_finance_transactions')}: {stats['today_transactions']}\n\n"
        f"{t(lang, 'admin_finance_month')}:\n"
        f"{t(lang, 'admin_finance_turnover')}: {stats['month_turnover']}\n"
        f"{t(lang, 'admin_finance_deposits')}: {stats.get('month_deposits', 0)}\n"
        f"{t(lang, 'admin_finance_transactions')}: {stats['month_transactions']}\n\n"
        f"{t(lang, 'admin_finance_total')}:\n"
        f"{t(lang, 'admin_finance_turnover')}: {stats['total_turnover']}\n"
        f"{t(lang, 'admin_finance_deposits')}: {stats.get('total_deposits', 0)}\n"
        f"{t(lang, 'admin_finance_transactions')}: {stats['total_transactions']}\n\n"
        f"{t(lang, 'admin_finance_premium_active')}: {stats['active_premium']}"
    )

    await callback.message.edit_text(
        text,
        reply_markup=finance_back_keyboard(lang)
    )

    await callback.answer()


# ================= DASHBOARD =================

@router.callback_query(F.data == "admin:dashboard")
async def show_dashboard(callback: CallbackQuery):
    if not admin_service.has_access(callback.from_user.id):
        return
    lang = await get_lang(callback.from_user.id)
    activity = await analytics_service.get_activity_counts()
    user_stats = await db.get_users_stats()
    financial = await db.get_financial_stats()
    ai_weekly = await db.get_ai_stats_weekly()
    ai_total = sum(ai_weekly.values())
    lines = [
        f"<b>{t(lang, 'admin_dashboard')}</b>",
        "",
        f"DAU: {activity['dau']} | WAU: {activity['wau']} | MAU: {activity['mau']}",
        f"{t(lang, 'admin_stats_new_users')}: {user_stats['users_today']} | 7d: {user_stats['users_week']} | {t(lang, 'admin_stats_total')}: {user_stats['total_users']}",
        "",
        f"{t(lang, 'admin_dashboard_turnover')}: {financial['today_turnover']} | {t(lang, 'admin_dashboard_month')}: {financial['month_turnover']} | Premium: {financial['active_premium']}",
        "",
        f"{t(lang, 'admin_dashboard_ai_7d')}: GitHub {ai_weekly.get('github', 0)} | PDF {ai_weekly.get('pdf', 0)} | Excel {ai_weekly.get('excel', 0)} | Photo {ai_weekly.get('photo', 0)} | {t(lang, 'admin_stats_total')}: {ai_total}",
    ]
    await callback.message.edit_text(
        "\n".join(lines),
        reply_markup=finance_back_keyboard(lang),
    )
    await callback.answer()


# ================= USER STATS =================

@router.callback_query(F.data == "admin:stats")
async def show_stats(callback: CallbackQuery):
    if not admin_service.has_access(callback.from_user.id):
        return

    stats = await analytics_service.get_users_stats()
    activity = await analytics_service.get_activity_counts()
    lang = await get_lang(callback.from_user.id)
    dau, wau, mau = activity["dau"], activity["wau"], activity["mau"]

    text = (
        f"<b>{t(lang, 'admin_stats_users')}</b>\n\n"
        f"{t(lang, 'admin_stats_activity')}:\n"
        f"DAU: {dau} | WAU: {wau} | MAU: {mau}\n\n"
        f"{t(lang, 'admin_stats_registrations')}:\n"
        f"{t(lang, 'admin_stats_today')}: {stats['users_today']}\n"
        f"{t(lang, 'admin_stats_7d')}: {stats['users_week']}\n"
        f"{t(lang, 'admin_stats_30d')}: {stats['users_month']}\n"
        f"{t(lang, 'admin_stats_total')}: {stats['total_users']}\n\n"
        f"<b>{t(lang, 'admin_stats_conversion')}</b>: {stats['conversion']}%\n"
        f"Premium: {stats['active_premium']}"
    )

    await callback.message.edit_text(
        text,
        reply_markup=finance_back_keyboard(lang)
    )
    await callback.answer()


# ================= REFERRAL STATS =================

@router.callback_query(F.data == "admin:referral_stats")
async def show_referral_stats(callback: CallbackQuery):
    if not admin_service.has_access(callback.from_user.id):
        return

    rows = await db.get_referral_stats(limit=25)
    lang = await get_lang(callback.from_user.id)

    title = f"<b>{t(lang, 'admin_referral_top')}</b>\n\n"
    if not rows:
        text = title + t(lang, "admin_referral_no_data")
    else:
        lines = [f"{t(lang, 'admin_referral_count')} | {t(lang, 'admin_referral_bonus')} | @username (ID)"]
        for i, r in enumerate(rows, 1):
            lines.append(f"{i}. {r['referral_count']} | {r['total_bonus']:.0f} | @{r['username']} ({r['referrer_id']})")
        text = title + "\n".join(lines)

    await callback.message.edit_text(
        text,
        reply_markup=finance_back_keyboard(lang)
    )
    await callback.answer()


# ================= EXPORT CSV =================

@router.callback_query(F.data == "admin:export_csv")
async def export_csv(callback: CallbackQuery):
    if not admin_service.has_access(callback.from_user.id):
        return

    users = await db.get_all_users_export()
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["id", "username", "balance", "subscription", "created_at"])
    for u in users:
        writer.writerow([
            u["id"],
            u["username"],
            u["balance"],
            u["subscription"],
            u["created_at"],
        ])
    buf.seek(0)
    file = BufferedInputFile(buf.getvalue().encode("utf-8-sig"), filename="users.csv")

    await callback.message.answer_document(document=file)
    await callback.answer()


# ================= REPLY TO USER =================

@router.callback_query(F.data.startswith("admin:reply:"))
async def ask_reply(callback: CallbackQuery, state: FSMContext):
    if not admin_service.has_access(callback.from_user.id):
        return

    user_id = int(callback.data.split(":")[2])
    await state.update_data(reply_target_user=user_id)
    await state.set_state(AdminStates.reply_to_user)
    lang = await get_lang(callback.from_user.id)
    await callback.message.answer(
        t(lang, "admin_enter_reply"),
        reply_markup=cancel_keyboard(lang)
    )
    await callback.answer()


@router.message(AdminStates.reply_to_user)
async def process_reply(message: Message, state: FSMContext):
    if not admin_service.has_access(message.from_user.id):
        return
    lang = await get_lang(message.from_user.id)
    if is_cancel_phrase(message.text):
        await state.clear()
        await message.answer(t(lang, "admin_panel"), reply_markup=admin_main_keyboard(lang, message.from_user.id))
        return

    data = await state.get_data()
    target_user_id = data.get("reply_target_user")
    if not target_user_id:
        await state.clear()
        return

    try:
        await message.bot.send_message(target_user_id, message.text)
        await db.log_admin_action(message.from_user.id, "reply", target_user_id)
        await message.answer(t(lang, "admin_reply_sent"))
    except Exception:
        await message.answer(t(lang, "admin_reply_failed"))
    await state.clear()


# ================= ADMIN LOGS =================

@router.callback_query(F.data == "admin:logs")
async def show_logs(callback: CallbackQuery):
    if not admin_service.has_access(callback.from_user.id):
        return

    logs = await db.get_admin_logs(limit=LOGS_LIMIT)
    lang = await get_lang(callback.from_user.id)
    text = _format_logs(lang, logs, None)
    await callback.message.edit_text(
        text,
        reply_markup=finance_back_keyboard(lang)
    )
    await callback.answer()


@router.callback_query(F.data.startswith("admin:logs:"))
async def show_logs_for_user(callback: CallbackQuery):
    if not admin_service.has_access(callback.from_user.id):
        return

    target_user_id = int(callback.data.split(":")[2])
    logs = await db.get_admin_logs(limit=LOGS_LIMIT, target_user_id=target_user_id)
    lang = await get_lang(callback.from_user.id)
    text = _format_logs(lang, logs, target_user_id)
    await callback.message.edit_text(
        text,
        reply_markup=logs_back_keyboard(lang, target_user_id)
    )
    await callback.answer()


def _format_logs(lang: str, logs: list, target_user_id: int | None) -> str:
    if target_user_id:
        title = f"<b>{t(lang, 'admin_logs_user')}</b> (ID: {target_user_id})\n\n"
    else:
        title = f"<b>{t(lang, 'admin_logs')}</b>\n\n"
    if not logs:
        return title + t(lang, "admin_logs_empty")
    lines = []
    for log in logs:
        dt = format_datetime(log.get("created_at"), None, lang)
        lines.append(f"{dt} | admin:{log.get('admin_id')} | {log.get('action')} | → {log.get('target_user') or '-'}")
    return title + "\n".join(lines[:LOGS_LIMIT])


# ================= ADD BALANCE =================

@router.callback_query(F.data.startswith("admin:add_balance:"))
async def ask_balance(callback: CallbackQuery, state: FSMContext):
    if not admin_service.is_admin(callback.from_user.id):
        return

    user_id = int(callback.data.split(":")[2])

    await state.update_data(target_user=user_id)
    await state.set_state(AdminStates.add_balance)

    lang = await get_lang(callback.from_user.id)
    await callback.message.answer(
        t(lang, "admin_enter_amount"),
        reply_markup=cancel_keyboard(lang)
    )
    await callback.answer()


@router.message(AdminStates.add_balance)
async def process_balance(message: Message, state: FSMContext):
    if not admin_service.is_admin(message.from_user.id):
        return
    lang = await get_lang(message.from_user.id)
    if is_cancel_phrase(message.text):
        await state.clear()
        await message.answer(t(lang, "admin_panel"), reply_markup=admin_main_keyboard(lang, message.from_user.id))
        return

    data = await state.get_data()
    user_id = data.get("target_user")

    try:
        amount = float(message.text.replace(",", "."))
    except ValueError:
        await message.answer(t(lang, "admin_invalid_amount"))
        return

    success = await admin_service.add_balance(
        message.from_user.id,
        user_id,
        amount
    )

    if success:
        await message.answer(t(lang, "admin_balance_updated"))
        target = await db.get_user(user_id)
        target_lang = (target.get("language") or "ru") if target else "ru"
        await notifications.send_if_enabled(
            message.bot,
            user_id,
            t(target_lang, "balance_topped_up").format(amount=amount),
            "balance",
        )
    else:
        await message.answer(t(lang, "admin_balance_update_failed"))

    await state.clear()


# ================= SEARCH =================

@router.callback_query(F.data == "admin:search")
async def ask_search(callback: CallbackQuery, state: FSMContext):
    lang = await get_lang(callback.from_user.id)

    await state.set_state(AdminStates.search)
    await callback.message.answer(
        t(lang, "admin_search_hint"),
        reply_markup=cancel_keyboard(lang)
    )
    await callback.answer()


@router.message(AdminStates.search)
async def perform_search(message: Message, state: FSMContext):
    lang = await get_lang(message.from_user.id)
    if is_cancel_phrase(message.text):
        await state.clear()
        await message.answer(t(lang, "admin_panel"), reply_markup=admin_main_keyboard(lang, message.from_user.id))
        return

    results = await db.search_users(message.text.strip())

    if not results:
        await message.answer(t(lang, "admin_user_not_found"))
        await state.clear()
        return

    for user in results:
        await message.answer(
            f"ID: {user['id']}\n"
            f"@{user.get('username','-')}\n"
            f"{t(lang,'admin_balance')}: {user['balance']}\n"
            f"{t(lang,'admin_subscription')}: {user['subscription']}\n"
            f"{t(lang,'admin_banned')}: {user['banned']}",
            reply_markup=user_card_keyboard(user["id"], lang, message.from_user.id)
        )

    await state.clear()


# ================= BROADCAST =================

# ================= BROADCAST + TEMPLATES =================

@router.callback_query(F.data == "admin:broadcast")
async def broadcast_choice(callback: CallbackQuery, state: FSMContext):
    if not admin_service.is_admin(callback.from_user.id):
        return
    await state.clear()
    lang = await get_lang(callback.from_user.id)
    templates = await db.get_broadcast_templates()
    text = t(lang, "admin_broadcast_choose")
    await callback.message.edit_text(
        text,
        reply_markup=broadcast_choice_keyboard(lang, templates)
    )
    await callback.answer()


@router.callback_query(F.data.startswith("admin:template:"))
async def broadcast_use_template(callback: CallbackQuery, state: FSMContext):
    if not admin_service.is_admin(callback.from_user.id):
        return
    lang = await get_lang(callback.from_user.id)
    part = callback.data.split(":")[-1]
    if not part.isdigit():
        await callback.answer()
        return
    tid = int(part)
    tmpl = await db.get_broadcast_template(tid)
    if not tmpl:
        await callback.answer(t(lang, "admin_template_not_found"), show_alert=True)
        return
    await state.update_data(broadcast_text=tmpl["body"], broadcast_template_id=tid)
    count = await db.count_users_for_promo_broadcast()
    preview = (tmpl["body"][:500] + "…") if len(tmpl["body"]) > 500 else tmpl["body"]
    header = f"<b>{t(lang, 'admin_broadcast_preview')}</b>\n{t(lang, 'admin_broadcast_recipients_count').format(count=count)}\n\n{preview}"
    await callback.message.edit_text(
        header,
        reply_markup=broadcast_confirm_keyboard(lang, template_id=tid)
    )
    await callback.answer()


@router.callback_query(F.data == "admin:broadcast_back_to_choice")
async def broadcast_back_to_choice(callback: CallbackQuery, state: FSMContext):
    if not admin_service.is_admin(callback.from_user.id):
        return
    await state.clear()
    lang = await get_lang(callback.from_user.id)
    templates = await db.get_broadcast_templates()
    await callback.message.edit_text(
        t(lang, "admin_broadcast_choose"),
        reply_markup=broadcast_choice_keyboard(lang, templates)
    )
    await callback.answer()


@router.callback_query(F.data.startswith("admin:template_del:"))
async def template_del_confirm(callback: CallbackQuery, state: FSMContext):
    if not admin_service.is_admin(callback.from_user.id):
        return
    lang = await get_lang(callback.from_user.id)
    part = callback.data.split(":")[-1]
    if not part.isdigit():
        await callback.answer()
        return
    tid = int(part)
    tmpl = await db.get_broadcast_template(tid)
    if not tmpl:
        await callback.answer(t(lang, "admin_template_not_found"), show_alert=True)
        return
    name = (tmpl.get("name") or "")[:50]
    confirm_text = t(lang, "admin_template_delete_confirm").format(name=name)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text=t(lang, "admin_confirm_yes"), callback_data=f"admin:template_del_ok:{tid}"),
            InlineKeyboardButton(text=t(lang, "back"), callback_data="admin:broadcast_back_to_choice"),
        ]
    ])
    await callback.message.edit_text(confirm_text, reply_markup=kb)
    await callback.answer()


@router.callback_query(F.data.startswith("admin:template_del_ok:"))
async def template_del_execute(callback: CallbackQuery, state: FSMContext):
    if not admin_service.is_admin(callback.from_user.id):
        return
    part = callback.data.split(":")[-1]
    if not part.isdigit():
        await callback.answer()
        return
    tid = int(part)
    await db.delete_broadcast_template(tid)
    await state.clear()
    lang = await get_lang(callback.from_user.id)
    templates = await db.get_broadcast_templates()
    await callback.message.edit_text(
        t(lang, "admin_template_deleted") + "\n\n" + t(lang, "admin_broadcast_choose"),
        reply_markup=broadcast_choice_keyboard(lang, templates)
    )
    await callback.answer()


# ================= EDIT TEMPLATE =================

@router.callback_query(F.data.startswith("admin:template_edit:"))
async def template_edit_start(callback: CallbackQuery, state: FSMContext):
    if not admin_service.is_admin(callback.from_user.id):
        return
    lang = await get_lang(callback.from_user.id)
    part = callback.data.split(":")[-1]
    if not part.isdigit():
        await callback.answer()
        return
    tid = int(part)
    tmpl = await db.get_broadcast_template(tid)
    if not tmpl:
        await callback.answer(t(lang, "admin_template_not_found"), show_alert=True)
        return
    await state.update_data(edit_template_id=tid)
    await state.set_state(AdminStates.edit_template_name)
    await callback.message.answer(
        t(lang, "admin_template_enter_name") + f"\n({t(lang, 'admin_template_current')}: {tmpl.get('name', '')[:50]})",
        reply_markup=cancel_keyboard(lang)
    )
    await callback.answer()


@router.message(AdminStates.edit_template_name)
async def template_edit_name(message: Message, state: FSMContext):
    if not admin_service.is_admin(message.from_user.id):
        return
    lang = await get_lang(message.from_user.id)
    if is_cancel_phrase(message.text):
        await state.clear()
        await message.answer(t(lang, "admin_panel"), reply_markup=admin_main_keyboard(lang, message.from_user.id))
        return
    await state.update_data(edit_template_name=message.text.strip())
    await state.set_state(AdminStates.edit_template_body)
    await message.answer(t(lang, "admin_template_enter_body"), reply_markup=cancel_keyboard(lang))


@router.message(AdminStates.edit_template_body)
async def template_edit_body(message: Message, state: FSMContext):
    if not admin_service.is_admin(message.from_user.id):
        return
    lang = await get_lang(message.from_user.id)
    if is_cancel_phrase(message.text):
        await state.clear()
        await message.answer(t(lang, "admin_panel"), reply_markup=admin_main_keyboard(lang, message.from_user.id))
        return
    data = await state.get_data()
    tid = data.get("edit_template_id")
    name = data.get("edit_template_name", "")
    if not tid:
        await state.clear()
        return
    await db.update_broadcast_template(tid, name, message.text or "")
    await state.clear()
    await message.answer(t(lang, "admin_template_updated"), reply_markup=admin_main_keyboard(lang, message.from_user.id))


# ================= EXPORT TEMPLATES =================

@router.callback_query(F.data == "admin:export_templates")
async def export_templates(callback: CallbackQuery):
    if not admin_service.is_admin(callback.from_user.id):
        return
    templates = await db.get_broadcast_templates()
    data = json.dumps(
        [{"id": t["id"], "name": t["name"], "body": t["body"]} for t in templates],
        ensure_ascii=False,
        indent=2,
    )
    file = BufferedInputFile(data.encode("utf-8"), filename="broadcast_templates.json")
    await callback.message.answer_document(document=file)
    await callback.answer()


@router.callback_query(F.data == "admin:broadcast_test")
async def broadcast_send_me(callback: CallbackQuery, state: FSMContext):
    if not admin_service.is_admin(callback.from_user.id):
        return
    lang = await get_lang(callback.from_user.id)
    data = await state.get_data()
    text = data.get("broadcast_text")
    if not text:
        await callback.answer(t(lang, "admin_broadcast_no_text"), show_alert=True)
        return
    try:
        await callback.bot.send_message(callback.from_user.id, text)
        await callback.answer(t(lang, "admin_broadcast_send_me_done"))
    except Exception:
        await callback.answer(t(lang, "admin_broadcast_send_me_failed"), show_alert=True)


@router.callback_query(F.data == "admin:broadcast_do")
async def broadcast_execute(callback: CallbackQuery, state: FSMContext):
    if not admin_service.is_admin(callback.from_user.id):
        return
    data = await state.get_data()
    text = data.get("broadcast_text")
    lang = await get_lang(callback.from_user.id)
    if not text:
        await callback.answer(t(lang, "admin_broadcast_no_text"), show_alert=True)
        return
    if len(text) > BROADCAST_MAX_LENGTH:
        await callback.answer(t(lang, "admin_broadcast_too_long"), show_alert=True)
        return
    chat_id = callback.message.chat.id if callback.message else 0
    msg_id = callback.message.message_id if callback.message else 0
    run_id, err = await broadcast_service.start_broadcast(
        callback.bot,
        callback.from_user.id,
        text,
        edit_target=(chat_id, msg_id) if callback.message else None,
    )
    await state.clear()
    if err:
        await callback.answer(err, show_alert=True)
        return
    await callback.message.edit_text(
        t(lang, "admin_broadcast_started").format(run_id=run_id),
        reply_markup=broadcast_run_control_keyboard(lang, run_id, is_paused=False),
    )
    await callback.answer()


@router.callback_query(F.data == "admin:broadcast_schedule")
async def broadcast_schedule_start(callback: CallbackQuery, state: FSMContext):
    if not admin_service.is_admin(callback.from_user.id):
        return
    data = await state.get_data()
    if not data.get("broadcast_text"):
        await callback.answer(t(await get_lang(callback.from_user.id), "admin_broadcast_no_text"), show_alert=True)
        return
    await state.set_state(AdminStates.broadcast_schedule_enter_time)
    lang = await get_lang(callback.from_user.id)
    await callback.message.edit_text(
        t(lang, "admin_broadcast_schedule_enter_time"),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=t(lang, "cancel"), callback_data="admin:broadcast_back_to_choice")],
        ]),
    )
    await callback.answer()


@router.message(AdminStates.broadcast_schedule_enter_time, F.text)
async def broadcast_schedule_enter_time(message: Message, state: FSMContext):
    if not admin_service.is_admin(message.from_user.id):
        return
    lang = await get_lang(message.from_user.id)
    if is_cancel_phrase(message.text or ""):
        await state.clear()
        templates = await db.get_broadcast_templates()
        await message.answer(
            t(lang, "admin_broadcast_choose"),
            reply_markup=broadcast_choice_keyboard(lang, templates),
        )
        return
    text = (message.text or "").strip()
    run_at = None
    for fmt in ("%d.%m.%Y %H:%M", "%Y-%m-%d %H:%M"):
        try:
            run_at = datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
            break
        except ValueError:
            continue
    if run_at is None or run_at <= datetime.now(timezone.utc):
        await message.answer(t(lang, "admin_broadcast_schedule_invalid"))
        return
    data = await state.get_data()
    broadcast_text = data.get("broadcast_text") or ""
    if not broadcast_text:
        await state.clear()
        await message.answer(t(lang, "admin_broadcast_choose"), reply_markup=admin_main_keyboard(lang, message.from_user.id))
        return
    try:
        await db.create_scheduled_broadcast(message.from_user.id, broadcast_text, run_at)
    except Exception:
        await message.answer(t(lang, "admin_save_error"))
        return
    await state.clear()
    run_at_str = format_datetime(run_at, None, lang)
    await message.answer(
        t(lang, "admin_broadcast_scheduled").format(run_at=run_at_str),
        reply_markup=admin_main_keyboard(lang, message.from_user.id),
    )


@router.callback_query(F.data.startswith("broadcast:pause:"))
async def broadcast_pause(callback: CallbackQuery):
    if not admin_service.is_admin(callback.from_user.id):
        return
    run_id = int(callback.data.split(":")[-1])
    ok = await broadcast_service.pause_broadcast(run_id)
    lang = await get_lang(callback.from_user.id)
    if not ok:
        await callback.answer(t(lang, "admin_broadcast_not_running"), show_alert=True)
        return
    await callback.message.edit_text(
        t(lang, "admin_broadcast_paused").format(run_id=run_id),
        reply_markup=broadcast_run_control_keyboard(lang, run_id, is_paused=True),
    )
    await callback.answer(t(lang, "admin_broadcast_paused_short"))


@router.callback_query(F.data.startswith("broadcast:resume:"))
async def broadcast_resume(callback: CallbackQuery):
    if not admin_service.is_admin(callback.from_user.id):
        return
    run_id = int(callback.data.split(":")[-1])
    ok, err = await broadcast_service.resume_broadcast(
        callback.bot, run_id, callback.from_user.id
    )
    lang = await get_lang(callback.from_user.id)
    if not ok:
        await callback.answer(err or t(lang, "admin_broadcast_resume_failed"), show_alert=True)
        return
    await callback.message.edit_text(
        t(lang, "admin_broadcast_resumed").format(run_id=run_id),
        reply_markup=broadcast_run_control_keyboard(lang, run_id, is_paused=False),
    )
    await callback.answer(t(lang, "admin_broadcast_resumed_short"))


@router.callback_query(F.data.startswith("broadcast:stop:"))
async def broadcast_stop(callback: CallbackQuery):
    if not admin_service.is_admin(callback.from_user.id):
        return
    run_id = int(callback.data.split(":")[-1])
    await broadcast_service.stop_broadcast(run_id)
    lang = await get_lang(callback.from_user.id)
    await callback.message.edit_text(
        t(lang, "admin_broadcast_stopping").format(run_id=run_id),
        reply_markup=finance_back_keyboard(lang),
    )
    await callback.answer(t(lang, "admin_broadcast_stop_short"))


@router.callback_query(F.data == "admin:broadcast_custom")
async def broadcast_custom(callback: CallbackQuery, state: FSMContext):
    if not admin_service.is_admin(callback.from_user.id):
        return
    await state.clear()
    await state.set_state(AdminStates.broadcast)
    lang = await get_lang(callback.from_user.id)
    await callback.message.answer(
        t(lang, "admin_enter_broadcast"),
        reply_markup=cancel_keyboard(lang)
    )
    await callback.answer()


@router.message(AdminStates.broadcast)
async def send_broadcast(message: Message, state: FSMContext):
    if not admin_service.is_admin(message.from_user.id):
        return
    lang = await get_lang(message.from_user.id)
    if is_cancel_phrase(message.text):
        await state.clear()
        await message.answer(t(lang, "admin_panel"), reply_markup=admin_main_keyboard(lang, message.from_user.id))
        return

    text = message.text or ""
    if len(text) > BROADCAST_MAX_LENGTH:
        await message.answer(t(lang, "admin_broadcast_too_long"))
        return

    run_id, err = await broadcast_service.start_broadcast(
        message.bot,
        message.from_user.id,
        text,
    )
    await state.clear()
    if err:
        await message.answer(err)
        return
    await message.answer(
        t(lang, "admin_broadcast_started").format(run_id=run_id),
        reply_markup=broadcast_run_control_keyboard(lang, run_id, is_paused=False),
    )


# ================= ADD TEMPLATE =================

@router.callback_query(F.data == "admin:template_add")
async def template_add_start(callback: CallbackQuery, state: FSMContext):
    if not admin_service.is_admin(callback.from_user.id):
        return
    await state.set_state(AdminStates.add_template_name)
    lang = await get_lang(callback.from_user.id)
    await callback.message.answer(
        t(lang, "admin_template_enter_name"),
        reply_markup=cancel_keyboard(lang)
    )
    await callback.answer()


@router.message(AdminStates.add_template_name)
async def template_add_name(message: Message, state: FSMContext):
    if not admin_service.is_admin(message.from_user.id):
        return
    lang = await get_lang(message.from_user.id)
    if is_cancel_phrase(message.text):
        await state.clear()
        await message.answer(t(lang, "admin_panel"), reply_markup=admin_main_keyboard(lang, message.from_user.id))
        return
    await state.update_data(template_name=message.text.strip())
    await state.set_state(AdminStates.add_template_body)
    await message.answer(t(lang, "admin_template_enter_body"), reply_markup=cancel_keyboard(lang))


@router.message(AdminStates.add_template_body)
async def template_add_body(message: Message, state: FSMContext):
    if not admin_service.is_admin(message.from_user.id):
        return
    lang = await get_lang(message.from_user.id)
    if is_cancel_phrase(message.text):
        await state.clear()
        await message.answer(t(lang, "admin_panel"), reply_markup=admin_main_keyboard(lang, message.from_user.id))
        return
    data = await state.get_data()
    name = data.get("template_name") or t(lang, "admin_template_unnamed")
    await db.add_broadcast_template(name, message.text or "")
    await state.clear()
    await message.answer(t(lang, "admin_template_created"), reply_markup=admin_main_keyboard(lang, message.from_user.id))


# ================= BOT STATUS =================

@router.callback_query(F.data == "admin:status")
async def show_status(callback: CallbackQuery):
    if not admin_service.has_access(callback.from_user.id):
        return
    lang = await get_lang(callback.from_user.id)
    lines = [f"<b>{t(lang, 'admin_status_title')}</b>\n"]

    try:
        async with db.pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
        lines.append(t(lang, "admin_status_db_ok"))
    except Exception as e:
        lines.append(f"{t(lang, 'admin_status_db_fail')} {e!s}")

    try:
        from redis.asyncio import from_url
        r = from_url(Config.REDIS_URL)
        await r.ping()
        await r.aclose()
        lines.append(t(lang, "admin_status_redis_ok"))
    except Exception as e:
        lines.append(f"{t(lang, 'admin_status_redis_fail')} {e!s}")

    if Config.AI_API_KEY:
        lines.append(t(lang, "admin_status_ai_configured"))
    else:
        lines.append(t(lang, "admin_status_ai_not_configured"))

    await callback.message.edit_text(
        "\n".join(lines),
        reply_markup=finance_back_keyboard(lang)
    )
    await callback.answer()