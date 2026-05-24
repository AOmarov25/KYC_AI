from aiogram import Router, F
from aiogram.filters import CommandStart
from aiogram.types import (
    Message,
    CallbackQuery,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    FSInputFile,
)
from aiogram.fsm.context import FSMContext

from app.config import Config
from app.database.db import (
    activate_closed_test_access,
    create_user,
    get_closed_test_access_status,
    get_user,
    update_language,
    update_timezone,
    add_referral_bonus,
)
from app.ui.i18n import t, get_menu_greeting
from app.ui.keyboards import main_menu_keyboard
from app.states.onboarding import Onboarding

router = Router()
WINDOWS_KEY_EXAMPLE = "XXXXX-XXXXX-XXXXX-XXXXX-XXXXX"


async def _send_welcome_image_if_configured(message: Message) -> None:
    file_id = Config.WELCOME_IMAGE_FILE_ID.strip()
    if file_id:
        try:
            await message.answer_photo(file_id)
            return
        except Exception:
            pass

    image_path = Config.WELCOME_IMAGE_PATH.strip()
    if not image_path:
        return
    try:
        await message.answer_photo(FSInputFile(image_path))
    except Exception:
        pass


def language_keyboard():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Русский", callback_data="onb_lang_ru"),
                InlineKeyboardButton(text="English", callback_data="onb_lang_en"),
            ]
        ]
    )


def timezone_keyboard():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="UTC", callback_data="onb_tz_UTC"),
                InlineKeyboardButton(text="Europe/Moscow", callback_data="onb_tz_Moscow"),
            ],
            [
                InlineKeyboardButton(text="America/New_York", callback_data="onb_tz_NY"),
            ]
        ]
    )


def _parse_referrer_from_start(text: str | None) -> int | None:
    if not text or not text.startswith("/start"):
        return None
    parts = text.split(maxsplit=1)
    if len(parts) < 2 or not parts[1].startswith("ref_"):
        return None
    try:
        return int(parts[1][4:].strip())
    except ValueError:
        return None


@router.message(CommandStart())
async def start(message: Message, state: FSMContext):
    if not message.from_user:
        return

    user_id = message.from_user.id
    username = message.from_user.username or "unknown"
    referrer_id = _parse_referrer_from_start(message.text)

    is_new = await create_user(user_id, username, referrer_id)
    user = await get_user(user_id)

    if is_new and referrer_id and referrer_id != user_id:
        await add_referral_bonus(
            referrer_id,
            Config.REFERRAL_BONUS,
            user_id,
        )
        try:
            ref_user = await get_user(referrer_id)
            lang = (ref_user.get("language") or "ru") if ref_user else "ru"
            await message.bot.send_message(
                referrer_id,
                t(lang, "referral_bonus_received").format(amount=Config.REFERRAL_BONUS),
            )
        except Exception:
            pass

    if not user or user.get("banned"):
        return

    if Config.closed_test_enabled():
        access_status = await get_closed_test_access_status(user_id)
        if access_status == "expired":
            await state.clear()
            await message.answer(
                "⛔ Ваш бесплатный Enterprise trial (3 дня) завершён.\n"
                "Доступ к боту отключён."
            )
            return
        if access_status != "active":
            await state.set_state(Onboarding.waiting_access_code)
            await _send_welcome_image_if_configured(message)
            await message.answer(
                "🔒 Закрытый тест.\n"
                "Введите код доступа командой:\n"
                f"<code>/code {WINDOWS_KEY_EXAMPLE}</code>\n\n"
                "После активации получите Enterprise бесплатно на 3 дня."
            )
            return

    await _send_welcome_image_if_configured(message)

    # Новый пользователь (только что создан) или нет языка — показываем выбор языка
    lang_empty = not (user.get("language") and str(user.get("language")).strip())
    if is_new or lang_empty:
        await state.set_state(Onboarding.choosing_language)
        await message.answer(
            "<b>Select your language / Выберите язык</b>\n\n"
            "Русский — Russian\nEnglish — English",
            reply_markup=language_keyboard()
        )
        return

    # Есть язык, но нет timezone — ставим UTC по умолчанию и показываем меню
    if not user.get("timezone"):
        await update_timezone(user_id, "UTC")

    # Обычный старт: приветствие + меню
    lang = user["language"]
    await message.answer(
        get_menu_greeting(lang),
        reply_markup=main_menu_keyboard(lang)
    )


@router.callback_query(Onboarding.choosing_language, F.data.startswith("onb_lang_"))
async def set_language(callback: CallbackQuery, state: FSMContext):
    await callback.answer()

    lang = callback.data.split("_")[-1]
    if lang not in {"ru", "en"}:
        return

    await update_language(callback.from_user.id, lang)
    await update_timezone(callback.from_user.id, "UTC")
    await state.clear()
    if callback.message:
        await callback.message.edit_text(
            get_menu_greeting(lang),
            reply_markup=main_menu_keyboard(lang)
        )


@router.callback_query(Onboarding.choosing_timezone, F.data.startswith("onb_tz_"))
async def set_timezone(callback: CallbackQuery, state: FSMContext):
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

    user = await get_user(callback.from_user.id)
    lang = user.get("language") or "ru"

    await update_timezone(callback.from_user.id, tz)

    # Расширенный онбординг: экран «Как пользоваться»
    from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
    await callback.message.edit_text(
        t(lang, "onboarding_howto"),
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text=t(lang, "onboarding_skip"),
                        callback_data="onb_done"
                    )
                ]
            ]
        ),
    )


@router.callback_query(F.data == "onb_done")
async def onboarding_done(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    await state.clear()
    user = await get_user(callback.from_user.id)
    lang = (user.get("language") or "ru") if user else "ru"
    if callback.message:
        await callback.message.edit_text(
            get_menu_greeting(lang),
            reply_markup=main_menu_keyboard(lang)
        )


@router.message(Onboarding.waiting_access_code, F.text)
async def closed_test_code_inline(message: Message, state: FSMContext):
    if not message.text:
        return
    text = message.text.strip()
    if not text.startswith("/code "):
        await message.answer(f"Введите код в формате: <code>/code {WINDOWS_KEY_EXAMPLE}</code>")
        return
    code = text[6:].strip()
    ok, reason = await activate_closed_test_access(message.from_user.id, code)
    if not ok:
        if reason == "rate_limited":
            await message.answer("Слишком много попыток. Попробуйте позже.")
        elif reason == "trial_expired":
            await message.answer("⛔ Trial уже истёк. Доступ полностью отключён.")
        elif reason == "invalid_format":
            await message.answer(f"Код должен быть в формате: <code>{WINDOWS_KEY_EXAMPLE}</code>")
        else:
            await message.answer("Код недействителен или истёк.")
        return
    await state.clear()
    user = await get_user(message.from_user.id)
    lang = (user.get("language") or "ru") if user else "ru"
    await message.answer("✅ Код принят. Enterprise активирован бесплатно на 3 дня.")
    await message.answer(get_menu_greeting(lang), reply_markup=main_menu_keyboard(lang))


@router.message(F.text.startswith("/code"))
async def closed_test_code_command(message: Message, state: FSMContext):
    if not Config.closed_test_enabled():
        await message.answer("Команда доступна только в closed-test режиме.")
        return
    if not message.from_user:
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        await message.answer(f"Формат: <code>/code {WINDOWS_KEY_EXAMPLE}</code>")
        return
    ok, reason = await activate_closed_test_access(message.from_user.id, parts[1].strip())
    if not ok:
        if reason == "rate_limited":
            await message.answer("Слишком много попыток. Попробуйте позже.")
        elif reason == "trial_expired":
            await message.answer("⛔ Trial уже истёк. Доступ полностью отключён.")
        elif reason == "invalid_format":
            await message.answer(f"Код должен быть в формате: <code>{WINDOWS_KEY_EXAMPLE}</code>")
        else:
            await message.answer("Код недействителен или истёк.")
        return
    await state.clear()
    user = await get_user(message.from_user.id)
    lang = (user.get("language") or "ru") if user else "ru"
    await message.answer("✅ Код принят. Enterprise активирован бесплатно на 3 дня.")
    await message.answer(get_menu_greeting(lang), reply_markup=main_menu_keyboard(lang))
