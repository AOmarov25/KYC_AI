from aiogram import Router, F
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton

from app.config import Config
from app.database.db import get_user, update_language
from app.ui.i18n import t, get_menu_greeting
from app.ui.keyboards import main_menu_keyboard

router = Router()


async def _lang(user_id: int) -> str:
    user = await get_user(user_id)
    return (user.get("language") or "ru") if user else "ru"


def _language_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Русский", callback_data="menu_lang_ru"),
                InlineKeyboardButton(text="English", callback_data="menu_lang_en"),
            ]
        ]
    )


@router.callback_query(F.data == "menu:lang")
async def menu_lang(callback: CallbackQuery):
    await callback.answer()
    if not callback.message:
        return
    lang = await _lang(callback.from_user.id)
    await callback.message.edit_text(
        f"<b>{t(lang, 'choose_language')}</b>",
        reply_markup=_language_keyboard(),
    )


@router.callback_query(F.data.in_({"menu_lang_ru", "menu_lang_en"}))
async def menu_set_lang(callback: CallbackQuery):
    await callback.answer()
    if not callback.message:
        return
    lang = "ru" if callback.data == "menu_lang_ru" else "en"
    await update_language(callback.from_user.id, lang)
    await callback.message.edit_text(
        get_menu_greeting(lang),
        reply_markup=main_menu_keyboard(lang),
    )


def _deposit_keyboard(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=t(lang, "support"), url=f"https://t.me/{Config.SUPPORT_USERNAME}")],
        [InlineKeyboardButton(text=t(lang, "back"), callback_data="menu:back_from_deposit")],
    ])


def _premium_keyboard(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=t(lang, "support"), url=f"https://t.me/{Config.SUPPORT_USERNAME}")],
        [InlineKeyboardButton(text=t(lang, "back"), callback_data="menu:back_from_premium")],
    ])


@router.callback_query(F.data == "menu:deposit")
async def menu_deposit(callback: CallbackQuery):
    await callback.answer()
    if not callback.message:
        return
    lang = await _lang(callback.from_user.id)
    await callback.message.edit_text(
        t(lang, "deposit_howto"),
        reply_markup=_deposit_keyboard(lang),
    )


@router.callback_query(F.data == "menu:buy")
async def menu_premium(callback: CallbackQuery):
    await callback.answer()
    if not callback.message:
        return
    lang = await _lang(callback.from_user.id)
    text = f"{t(lang, 'premium_benefits')}\n\n{t(lang, 'premium_howto')}"
    await callback.message.edit_text(text, reply_markup=_premium_keyboard(lang))


@router.callback_query(F.data == "menu:notes")
async def menu_notes(callback: CallbackQuery):
    await callback.answer()
    if not callback.message:
        return
    lang = await _lang(callback.from_user.id)
    await callback.message.edit_text(
        t(lang, "notes_help"),
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text=t(lang, "back"), callback_data="menu:back_from_premium")]
            ]
        ),
    )


@router.callback_query(F.data.in_({"menu:back_from_deposit", "menu:back_from_premium"}))
async def menu_back_from_sub(callback: CallbackQuery):
    await callback.answer()
    if not callback.message:
        return
    lang = await _lang(callback.from_user.id)
    await callback.message.edit_text(get_menu_greeting(lang), reply_markup=main_menu_keyboard(lang))
