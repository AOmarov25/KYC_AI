from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from app.ui.i18n import t
from app.config import Config


# ================= MAIN MENU =================


def main_menu_keyboard(lang: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()

    builder.button(text=t(lang, "profile"), callback_data="profile")
    builder.button(text=t(lang, "service"), callback_data="menu:use")
    builder.button(text=t(lang, "notes"), callback_data="menu:notes")
    builder.button(text=t(lang, "balance"), callback_data="menu:deposit")
    builder.button(text=t(lang, "premium"), callback_data="menu:buy")

    builder.button(
        text=t(lang, "channel"),
        url=f"https://t.me/{Config.CHANNEL_USERNAME.lstrip('@')}"
    )
    builder.button(
        text=t(lang, "chat"),
        url=Config.CHAT_URL
    )
    builder.button(
        text=t(lang, "support"),
        url=f"https://t.me/{Config.SUPPORT_USERNAME}"
    )

    # 2 столбца для первых 5 кнопок, затем по одной в ряд (канал, чат, поддержка)
    builder.adjust(2, 2, 1, 1, 1, 1)

    return builder.as_markup()


# ================= ADMIN PANEL =================

def admin_panel_keyboard(lang: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()

    builder.button(text=t(lang, "stats"), callback_data="admin:stats")
    builder.button(text=t(lang, "users"), callback_data="admin:users")
    builder.button(text=t(lang, "back"), callback_data="admin:back")

    builder.adjust(2, 1)

    return builder.as_markup()


# ================= ADMIN USER ACTIONS =================

def admin_user_actions_keyboard(lang: str, user_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()

    builder.button(
        text="Grant Premium" if lang == "en" else "Выдать Premium",
        callback_data=f"admin:premium:{user_id}"
    )

    builder.button(
        text="Ban" if lang == "en" else "Заблокировать",
        callback_data=f"admin:ban:{user_id}"
    )

    builder.button(
        text="Unban" if lang == "en" else "Разблокировать",
        callback_data=f"admin:unban:{user_id}"
    )

    builder.button(
        text=t(lang, "back"),
        callback_data="admin:back"
    )

    builder.adjust(1)

    return builder.as_markup()

def users_pagination_keyboard(lang: str, page: int):
    from aiogram.utils.keyboard import InlineKeyboardBuilder
    from app.ui.i18n import t

    builder = InlineKeyboardBuilder()

    if page > 0:
        builder.button(text="⬅️ Prev", callback_data=f"admin:users_page:{page-1}")

    builder.button(text="➡️ Next", callback_data=f"admin:users_page:{page+1}")

    builder.button(text=t(lang, "back"), callback_data="admin:back")

    builder.adjust(2, 1)

    return builder.as_markup()
