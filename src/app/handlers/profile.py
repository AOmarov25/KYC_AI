from aiogram import Router, F
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
import logging

from app.config import Config
from app.database.db import (
    get_user,
    update_language,
    update_timezone,
    count_referrals,
    get_user_transactions,
    update_notification_setting,
)
from app.ui.i18n import t, get_menu_greeting
from app.ui.keyboards import main_menu_keyboard
from app.utils.datetime_format import format_datetime

router = Router()
logger = logging.getLogger(__name__)


# ================= HELPERS =================

async def get_lang(user_id: int) -> str:
    user = await get_user(user_id)
    if not user:
        return "ru"
    return user.get("language") or "ru"


# ================= KEYBOARDS =================

def profile_keyboard(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=t(lang, "timezone"),
                    callback_data="timezone"
                ),
                InlineKeyboardButton(
                    text=t(lang, "language"),
                    callback_data="language"
                ),
            ],
            [
                InlineKeyboardButton(
                    text=t(lang, "notifications"),
                    callback_data="profile:notifications"
                ),
            ],
            [
                InlineKeyboardButton(
                    text=t(lang, "referral_invite_btn"),
                    callback_data="profile:referral"
                ),
            ],
            [
                InlineKeyboardButton(
                    text=t(lang, "history_operations"),
                    callback_data="profile:history"
                ),
            ],
            [
                InlineKeyboardButton(
                    text=t(lang, "back"),
                    callback_data="back_to_menu"
                )
            ]
        ]
    )


def _notif_row_label(lang: str, key: str, enabled: bool) -> str:
    labels = {
        "balance": t(lang, "notif_balance"),
        "premium": t(lang, "notif_premium"),
        "promo": t(lang, "notif_promo"),
    }
    on_off = t(lang, "notifications_on") if enabled else t(lang, "notifications_off")
    return f"{labels.get(key, key)}: {on_off}"


def notifications_settings_keyboard(lang: str, user: dict) -> InlineKeyboardMarkup:
    def _get(key: str) -> bool:
        v = user.get(f"notifications_{key}")
        return v is not False

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=_notif_row_label(lang, "balance", _get("balance")),
                    callback_data="profile:notif_toggle:balance"
                )
            ],
            [
                InlineKeyboardButton(
                    text=_notif_row_label(lang, "premium", _get("premium")),
                    callback_data="profile:notif_toggle:premium"
                )
            ],
            [
                InlineKeyboardButton(
                    text=_notif_row_label(lang, "promo", _get("promo")),
                    callback_data="profile:notif_toggle:promo"
                )
            ],
            [
                InlineKeyboardButton(
                    text=t(lang, "back"),
                    callback_data="profile"
                )
            ]
        ]
    )


# ================= RENDER PROFILE =================

async def render_profile(callback: CallbackQuery):
    if not callback.message:
        return

    user = await get_user(callback.from_user.id)
    if not user:
        return

    if user.get("banned"):
        logger.warning(f"Banned user tried profile: {user['id']}")
        return

    lang = user.get("language") or "ru"
    referrals_count = await count_referrals(callback.from_user.id)

    text = (
        f"<b>{t(lang,'profile')}</b>\n\n"
        f"ID: {user['id']}\n"
        f"{t(lang,'plan')}: {user['subscription']}\n"
        f"{t(lang,'balance')}: {user['balance']}\n"
        f"{t(lang,'referral_count')}: {referrals_count}\n"
        f"{t(lang,'language')}: {user['language']}\n"
        f"{t(lang,'timezone')}: {user['timezone']}\n\n"
        f"{t(lang, 'referral_invite').format(amount=Config.REFERRAL_BONUS)}"
    )

    try:
        await callback.message.edit_text(
            text=text,
            reply_markup=profile_keyboard(lang)
        )
    except Exception:
        pass


# ================= PROFILE =================

@router.callback_query(F.data == "profile")
async def profile(callback: CallbackQuery):
    await callback.answer()
    await render_profile(callback)


# ================= LANGUAGE =================

@router.callback_query(F.data == "language")
async def choose_language(callback: CallbackQuery):
    await callback.answer()

    if not callback.message:
        return

    lang = await get_lang(callback.from_user.id)

    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Русский", callback_data="set_lang_ru"),
                InlineKeyboardButton(text="English", callback_data="set_lang_en"),
            ]
        ]
    )

    try:
        await callback.message.edit_text(
            f"<b>{t(lang,'choose_language')}</b>",
            reply_markup=keyboard
        )
    except Exception:
        pass


@router.callback_query(F.data.startswith("set_lang_"))
async def set_language(callback: CallbackQuery):
    await callback.answer()

    allowed_langs = {"ru", "en"}
    lang = callback.data.split("_")[-1]

    if lang not in allowed_langs:
        return

    await update_language(callback.from_user.id, lang)
    await render_profile(callback)


# ================= TIMEZONE =================

@router.callback_query(F.data == "timezone")
async def choose_timezone(callback: CallbackQuery):
    await callback.answer()

    if not callback.message:
        return

    lang = await get_lang(callback.from_user.id)

    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="UTC", callback_data="set_tz_UTC"),
                InlineKeyboardButton(text="Europe/Moscow", callback_data="set_tz_Moscow"),
            ],
            [
                InlineKeyboardButton(text="America/New_York", callback_data="set_tz_NY"),
            ]
        ]
    )

    try:
        await callback.message.edit_text(
            f"<b>{t(lang,'choose_timezone')}</b>",
            reply_markup=keyboard
        )
    except Exception:
        pass


@router.callback_query(F.data.startswith("set_tz_"))
async def set_timezone(callback: CallbackQuery):
    await callback.answer()

    tz_map = {
        "UTC": "UTC",
        "Moscow": "Europe/Moscow",
        "NY": "America/New_York"
    }

    key = callback.data.split("_")[-1]
    tz = tz_map.get(key)

    if not tz:
        return

    await update_timezone(callback.from_user.id, tz)
    await render_profile(callback)


# ================= HISTORY =================

def _history_back_keyboard(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=t(lang, "back"),
                    callback_data="profile"
                )
            ]
        ]
    )


def _tx_type_label(lang: str, tx_type: str) -> str:
    key = f"tx_type_{tx_type}"
    out = t(lang, key)
    return out if out != key else tx_type


@router.callback_query(F.data == "profile:history")
async def show_history(callback: CallbackQuery):
    await callback.answer()
    if not callback.message:
        return
    lang = await get_lang(callback.from_user.id)
    user = await get_user(callback.from_user.id)
    tz = (user.get("timezone") or "UTC") if user else "UTC"
    transactions = await get_user_transactions(callback.from_user.id, limit=30)
    if not transactions:
        text = f"<b>{t(lang, 'history_operations')}</b>\n\n{t(lang, 'history_empty')}"
    else:
        lines = [f"<b>{t(lang, 'history_operations')}</b>\n"]
        for tx in transactions:
            dt = format_datetime(tx.get("created_at"), tz, lang)
            label = _tx_type_label(lang, tx.get("type") or "")
            lines.append(f"{dt} | {label} | {tx.get('amount', 0)}")
        text = "\n".join(lines)
    try:
        await callback.message.edit_text(
            text=text,
            reply_markup=_history_back_keyboard(lang),
        )
    except Exception:
        pass


# ================= NOTIFICATIONS SETTINGS =================

async def _render_notifications_screen(callback: CallbackQuery):
    if not callback.message:
        return
    user = await get_user(callback.from_user.id)
    if not user:
        return
    lang = user.get("language") or "ru"
    text = f"<b>{t(lang, 'notif_settings_title')}</b>\n\n{t(lang, 'notif_settings_hint')}"
    try:
        await callback.message.edit_text(
            text=text,
            reply_markup=notifications_settings_keyboard(lang, user)
        )
    except Exception:
        pass


@router.callback_query(F.data == "profile:notifications")
async def open_notifications_settings(callback: CallbackQuery):
    await callback.answer()
    await _render_notifications_screen(callback)


@router.callback_query(F.data.startswith("profile:notif_toggle:"))
async def toggle_notification_type(callback: CallbackQuery):
    await callback.answer()
    if not callback.message:
        return
    part = callback.data.split(":", 2)[-1]
    if part not in ("balance", "premium", "promo"):
        return
    user = await get_user(callback.from_user.id)
    if not user:
        return
    current = user.get(f"notifications_{part}")
    new_value = current is False
    await update_notification_setting(callback.from_user.id, part, new_value)
    await _render_notifications_screen(callback)


# ================= REFERRAL LINK =================

@router.callback_query(F.data == "profile:referral")
async def show_referral_link(callback: CallbackQuery):
    await callback.answer()
    if not callback.message:
        return
    lang = await get_lang(callback.from_user.id)
    me = await callback.bot.get_me()
    username = (me.username or "").lstrip("@") or Config.BOT_USERNAME
    link = f"https://t.me/{username}?start=ref_{callback.from_user.id}" if username else "—"
    text = f"<b>{t(lang, 'referral_link')}</b>\n\n<code>{link}</code>"
    try:
        await callback.message.edit_text(
            text=text,
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text=t(lang, "back"),
                            callback_data="profile"
                        )
                    ]
                ]
            ),
        )
    except Exception:
        pass


# ================= BACK =================

@router.callback_query(F.data == "back_to_menu")
async def back_to_menu(callback: CallbackQuery):
    await callback.answer()

    if not callback.message:
        return

    user = await get_user(callback.from_user.id)
    if not user:
        return

    lang = user.get("language") or "ru"
    try:
        await callback.message.edit_text(
            text=get_menu_greeting(lang),
            reply_markup=main_menu_keyboard(lang)
        )
    except Exception:
        pass