from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

from app.ui.i18n import t
from app.services import admin_service

PAGE_SIZE = 15
LOGS_LIMIT = 30


def admin_main_keyboard(lang: str, admin_id: int | None = None) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(text=t(lang, "admin_filter_all"), callback_data="admin:filter:all"),
            InlineKeyboardButton(text=t(lang, "admin_filter_premium"), callback_data="admin:filter:premium"),
            InlineKeyboardButton(text=t(lang, "admin_filter_banned"), callback_data="admin:filter:banned"),
        ],
        [InlineKeyboardButton(text=t(lang, "admin_search"), callback_data="admin:search")],
        [InlineKeyboardButton(text=t(lang, "admin_stats_users"), callback_data="admin:stats")],
        [InlineKeyboardButton(text=t(lang, "admin_dashboard"), callback_data="admin:dashboard")],
        [
            InlineKeyboardButton(text=t(lang, "admin_export_csv"), callback_data="admin:export_csv"),
            InlineKeyboardButton(text=t(lang, "admin_logs"), callback_data="admin:logs"),
        ],
        [InlineKeyboardButton(text=t(lang, "admin_referral_stats"), callback_data="admin:referral_stats")],
    ]
    if admin_id is None or admin_service.is_admin(admin_id):
        rows.insert(2, [InlineKeyboardButton(text=t(lang, "admin_finance_title"), callback_data="admin:finance")])
        rows.append([InlineKeyboardButton(text=t(lang, "admin_broadcast"), callback_data="admin:broadcast")])
    rows.append([InlineKeyboardButton(text=t(lang, "admin_status"), callback_data="admin:status")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def users_keyboard(
    users: list,
    lang: str,
    filter_type: str,
    page: int = 0,
    total: int = 0,
) -> InlineKeyboardMarkup:
    keyboard = []
    for u in users:
        keyboard.append([
            InlineKeyboardButton(
                text=f"{u['id']} | @{u.get('username','-')} | {u['balance']}",
                callback_data=f"admin:user:{u['id']}"
            )
        ])
    row = []
    if page > 0:
        row.append(InlineKeyboardButton(
            text="◀",
            callback_data=f"admin:filter:{filter_type}:{page - 1}"
        ))
    if total > (page + 1) * PAGE_SIZE:
        row.append(InlineKeyboardButton(
            text="▶",
            callback_data=f"admin:filter:{filter_type}:{page + 1}"
        ))
    if row:
        keyboard.append(row)
    keyboard.append([InlineKeyboardButton(text=t(lang, "back"), callback_data="admin:back")])
    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def cancel_keyboard(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=t(lang, "cancel"), callback_data="admin:cancel")]
    ])


def broadcast_choice_keyboard(lang: str, templates: list) -> InlineKeyboardMarkup:
    rows = []
    for tmpl in templates:
        rows.append([
            InlineKeyboardButton(
                text=tmpl["name"][:50],
                callback_data=f"admin:template:{tmpl['id']}"
            )
        ])
    rows.append([
        InlineKeyboardButton(
            text=t(lang, "admin_template_custom"),
            callback_data="admin:broadcast_custom"
        )
    ])
    rows.append([
        InlineKeyboardButton(
            text=t(lang, "admin_template_add"),
            callback_data="admin:template_add"
        )
    ])
    rows.append([InlineKeyboardButton(text=t(lang, "admin_export_templates"), callback_data="admin:export_templates")])
    rows.append([InlineKeyboardButton(text=t(lang, "back"), callback_data="admin:back")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def broadcast_confirm_keyboard(lang: str, template_id: int | None = None) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text=t(lang, "admin_broadcast_send_confirm"), callback_data="admin:broadcast_do")],
        [InlineKeyboardButton(text=t(lang, "admin_broadcast_schedule"), callback_data="admin:broadcast_schedule")],
        [InlineKeyboardButton(text=t(lang, "admin_broadcast_send_me"), callback_data="admin:broadcast_test")],
        [
            InlineKeyboardButton(text=t(lang, "admin_back_to_templates"), callback_data="admin:broadcast_back_to_choice"),
            InlineKeyboardButton(text=t(lang, "back"), callback_data="admin:back"),
        ],
    ]
    if template_id is not None:
        rows.append([
            InlineKeyboardButton(text=t(lang, "admin_template_edit"), callback_data=f"admin:template_edit:{template_id}"),
            InlineKeyboardButton(text=t(lang, "admin_template_delete"), callback_data=f"admin:template_del:{template_id}"),
        ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def user_card_keyboard(target_user_id: int, lang: str, viewer_id: int) -> InlineKeyboardMarkup:
    rows = []
    if admin_service.is_admin(viewer_id):
        rows.append([
            InlineKeyboardButton(
                text=t(lang, "admin_grant_premium"),
                callback_data=f"admin:confirm_premium:{target_user_id}"
            )
        ])
        rows.append([
            InlineKeyboardButton(
                text=t(lang, "admin_add_balance"),
                callback_data=f"admin:add_balance:{target_user_id}"
            )
        ])
    rows.append([
        InlineKeyboardButton(
            text=t(lang, "admin_history_title"),
            callback_data=f"admin:history:{target_user_id}"
        )
    ])
    rows.append([
        InlineKeyboardButton(text=t(lang, "admin_reply"), callback_data=f"admin:reply:{target_user_id}"),
        InlineKeyboardButton(text=t(lang, "admin_logs_user"), callback_data=f"admin:logs:{target_user_id}"),
    ])
    if admin_service.is_admin(viewer_id):
        rows.append([
            InlineKeyboardButton(
                text=t(lang, "admin_ban_user"),
                callback_data=f"admin:confirm_ban:{target_user_id}"
            ),
            InlineKeyboardButton(
                text=t(lang, "admin_unban_user"),
                callback_data=f"admin:confirm_unban:{target_user_id}"
            )
        ])
    rows.append([InlineKeyboardButton(text=t(lang, "back"), callback_data="admin:back")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def confirm_keyboard(user_id: int, action: str, lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text=t(lang, "admin_confirm_yes"),
                callback_data=f"admin:do_{action}:{user_id}"
            ),
            InlineKeyboardButton(
                text=t(lang, "back"),
                callback_data=f"admin:user:{user_id}"
            )
        ]
    ])


def history_back_keyboard(user_id: int, lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=t(lang, "back"), callback_data=f"admin:user:{user_id}")]
    ])


def finance_back_keyboard(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=t(lang, "back"), callback_data="admin:back")]
    ])


def logs_back_keyboard(lang: str, user_id: int | None = None) -> InlineKeyboardMarkup:
    if user_id is not None:
        return InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=t(lang, "back"), callback_data=f"admin:user:{user_id}")]
        ])
    return finance_back_keyboard(lang)


def broadcast_run_control_keyboard(lang: str, run_id: int, is_paused: bool) -> InlineKeyboardMarkup:
    if is_paused:
        return InlineKeyboardMarkup(inline_keyboard=[
            [
                InlineKeyboardButton(text=t(lang, "admin_broadcast_resume"), callback_data=f"broadcast:resume:{run_id}"),
                InlineKeyboardButton(text=t(lang, "admin_broadcast_stop"), callback_data=f"broadcast:stop:{run_id}"),
            ],
            [InlineKeyboardButton(text=t(lang, "back"), callback_data="admin:back")],
        ])
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text=t(lang, "admin_broadcast_pause"), callback_data=f"broadcast:pause:{run_id}"),
            InlineKeyboardButton(text=t(lang, "admin_broadcast_stop"), callback_data=f"broadcast:stop:{run_id}"),
        ],
        [InlineKeyboardButton(text=t(lang, "back"), callback_data="admin:back")],
    ])
