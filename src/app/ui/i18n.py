from typing import Dict, Optional
import logging

logger = logging.getLogger(__name__)

DEFAULT_LANG = "ru"

TEXTS: Dict[str, Dict[str, str]] = {

    "ru": {

        # ===== HERO =====
        "hero_title": "Многозначная нейросеть KycAI",
        "hero_sub": "Решайте задачи любой сложности.",
        "hero_cta_channel_text": "наш информационный канал",
        "hero_cta_chat_text": "вступайте в чат",
        "hero_cta_template": "Подписывайтесь на {channel_link} и {chat_link} сообщества.",
        "subscribe_required": "Чтобы пользоваться ботом, подпишитесь на наш канал.",
        "subscribe_button": "Подписаться на канал",

        # ===== MENU =====
        "profile": "Кабинет",
        "service": "Сервис",
        "balance": "Баланс",
        "premium": "Premium",
        "notes": "Заметки",
        "channel": "Информационный канал",
        "chat": "Чат сообщества",
        "support": "Техническая поддержка",
        "back": "Назад",

        # ===== PROFILE =====
        "timezone": "Часовой пояс",
        "language": "Язык",
        "choose_timezone": "Выберите часовой пояс",
        "choose_language": "Выберите язык",
        "plan": "Тариф",
        "notifications": "Уведомления",
        "notifications_on": "Вкл",
        "notifications_off": "Выкл",
        "notifications_toggle_off": "Выключить уведомления",
        "notifications_toggle_on": "Включить уведомления",
        "notif_settings_title": "Настройки уведомлений",
        "notif_balance": "Баланс и лимиты",
        "notif_premium": "Premium",
        "notif_promo": "Рассылки и новости",
        "notif_settings_hint": "Выберите, какие уведомления получать.",
        "history_operations": "История операций",
        "history_empty": "Операций пока нет.",

        # ===== ONBOARDING =====
        "onboarding_howto": "Используйте меню для доступа к сервису, пополнения баланса и Premium. Удачи!",
        "onboarding_skip": "Продолжить",

        # ===== ADMIN MAIN =====
        "admin_panel": "Панель администратора",
        "admin_users": "Пользователи",

        # ===== ADMIN FILTERS =====
        "admin_filter_all": "Все",
        "admin_filter_premium": "Premium",
        "admin_filter_banned": "Заблокированные",

        # ===== ADMIN ACTIONS =====
        "admin_search": "Поиск пользователя",
        "admin_broadcast": "Рассылка",
        "admin_grant_premium": "Выдать Premium",
        "admin_add_balance": "Пополнить баланс",
        "admin_ban_user": "Заблокировать",
        "admin_unban_user": "Разблокировать",

        # ===== ADMIN USER INFO =====
        "admin_user_not_found": "Пользователь не найден",
        "admin_user_id": "ID",
        "admin_username": "Имя пользователя",
        "admin_balance": "Баланс",
        "admin_subscription": "Подписка",
        "admin_language": "Язык",
        "admin_timezone": "Часовой пояс",
        "admin_banned": "Заблокирован",

        # ===== ADMIN RESPONSES =====
        "admin_premium_granted": "Premium выдан",
        "admin_user_banned": "Пользователь заблокирован",
        "admin_user_unbanned": "Пользователь разблокирован",
        "admin_enter_amount": "Введите сумму",
        "admin_invalid_amount": "Некорректная сумма",
        "admin_balance_updated": "Баланс обновлён",
        "admin_enter_user_id": "Введите ID пользователя",
        "admin_search_hint": "Введите ID или @username пользователя:",
        "admin_enter_broadcast": "Введите текст рассылки",
        "cancel": "Отмена",
        "admin_confirm_ban": "Заблокировать пользователя?",
        "admin_confirm_unban": "Разблокировать пользователя?",
        "admin_confirm_premium": "Выдать Premium на 30 дней?",
        "admin_confirm_yes": "Да",
        "tx_type_deposit": "Пополнение",
        "tx_type_withdraw": "Списание",
        "tx_type_bonus": "Бонус",
        "tx_type_purchase": "Покупка",
        "tx_type_refund": "Возврат",
        "tx_type_referral_bonus": "Реферальный бонус",
        "tx_type_admin_adjustment": "Корректировка админа",
        "admin_broadcast_sent": "Рассылка отправлена пользователям",
        "admin_broadcast_promo_note": "Только пользователям с включёнными уведомлениями «Рассылки».",
        "admin_reply": "Написать",
        "admin_enter_reply": "Введите текст сообщения пользователю:",
        "admin_reply_sent": "Сообщение отправлено.",
        "admin_export_csv": "Скачать CSV",
        "admin_logs": "Логи админов",
        "admin_logs_user": "Действия по пользователю",
        "admin_stats_users": "Пользователи за период",
        "admin_stats_new_users": "Новые пользователи",
        "admin_dashboard": "Дашборд",
        "admin_stats_total": "Всего",
        "admin_dashboard_turnover": "Оборот сегодня",
        "admin_dashboard_month": "месяц",
        "admin_dashboard_ai_7d": "ИИ запросы (7 д)",
        "admin_stats_conversion": "Конверсия в Premium",
        "admin_referral_stats": "Реферальная статистика",
        "admin_referral_top": "Топ рефереров",
        "admin_referral_count": "Приглашено",
        "admin_referral_bonus": "Бонусов начислено",
        "admin_broadcast_choose": "Выберите шаблон или введите свой текст",
        "admin_template_custom": "Ввести свой текст",
        "admin_template_add": "Добавить шаблон",
        "admin_broadcast_preview": "Превью",
        "admin_broadcast_send_confirm": "Отправить",
        "admin_template_enter_name": "Введите название шаблона",
        "admin_template_enter_body": "Введите текст шаблона",
        "admin_template_created": "Шаблон добавлен.",
        "admin_template_updated": "Шаблон обновлён.",
        "admin_template_edit": "Изменить шаблон",
        "admin_export_templates": "Экспорт шаблонов",
        "admin_enter_password": "Введите пароль администратора:",
        "admin_password_wrong": "Неверный пароль.",
        "admin_password_cancelled": "Вход отменён.",
        "admin_2fa_sent": "Код подтверждения: <code>{code}</code>\nВведите его ниже (код действителен 5 мин).",
        "admin_2fa_expired": "Код истёк. Войдите снова (/admin).",
        "admin_2fa_wrong": "Неверный код.",
        "admin_broadcast_too_long": "Текст рассылки не должен превышать 4096 символов.",
        "admin_broadcast_failed": "Не доставлено",
        "admin_broadcast_send_me": "Отправить себе",
        "admin_broadcast_send_me_done": "Отправлено вам в ЛС.",
        "admin_broadcast_send_me_failed": "Не удалось отправить.",
        "admin_broadcast_schedule": "Отложенная рассылка",
        "admin_broadcast_schedule_enter_time": "Введите дату и время запуска (UTC): ДД.ММ.ГГГГ ЧЧ:ММ",
        "admin_broadcast_scheduled": "Рассылка запланирована на {run_at}.",
        "admin_broadcast_schedule_invalid": "Некорректная дата или время в прошлом. Формат: ДД.ММ.ГГГГ ЧЧ:ММ (UTC)",
        "admin_broadcast_no_text": "Нет текста рассылки.",
        "admin_broadcast_started": "Рассылка #{run_id} начата.",
        "admin_broadcast_pause": "⏸ Пауза",
        "admin_broadcast_resume": "▶ Продолжить",
        "admin_broadcast_stop": "❌ Остановить",
        "admin_broadcast_paused": "Рассылка #{run_id} на паузе.",
        "admin_broadcast_paused_short": "Пауза.",
        "admin_broadcast_resumed": "Рассылка #{run_id} продолжается.",
        "admin_broadcast_resumed_short": "Продолжаем.",
        "admin_broadcast_stopping": "Остановка рассылки #{run_id}…",
        "admin_broadcast_stop_short": "Остановка…",
        "admin_broadcast_not_running": "Рассылка не выполняется.",
        "admin_broadcast_resume_failed": "Не удалось продолжить.",
        "broadcast_report_line": "Доставлено: {sent} ({pct_sent}%) | Не доставлено: {failed} ({pct_failed}%) | Заблокировано: {blocked} ({pct_blocked}%)",
        "broadcast_report_done": "✅ Завершено.",
        "broadcast_report_paused": "⏸ На паузе. Нажмите «Продолжить» для возобновления.",
        "broadcast_report_stopped": "❌ Остановлено.",
        "broadcast_report_auto_stopped": "⚠️ Рассылка #{run_id} автоматически остановлена: доля заблокировавших {block_rate}% превысила порог {limit}%.",
        "report_weekly_ai_title": "📊 Еженедельный отчёт: запросы к ИИ (7 дней)",
        "report_weekly_ai_github": "GitHub: {count}",
        "report_weekly_ai_pdf": "PDF: {count}",
        "report_weekly_ai_excel": "Excel: {count}",
        "report_weekly_ai_photo": "Фото: {count}",
        "report_weekly_ai_total": "Всего: {total}",
        "admin_status": "Статус",

        # ===== STATS =====
        "stats": "Статистика",
        "stats_new_users": "Новые пользователи",

        # ===== ACCESS =====
        "access_denied": "Доступ запрещён.",
        "not_found": "Пользователь не найден",
        "invalid_id": "Некорректный ID",
        "coming_soon": "В разработке.",
        "deposit_howto": "Пополнение баланса: свяжитесь с поддержкой или администратором.",
        "premium_benefits": "Premium: запросы к сервису без списания с баланса, приоритетная поддержка.",
        "premium_howto": "Оформить Premium: напишите в поддержку.",
        "balance_topped_up": "Вам начислено {amount} на баланс.",
        "admin_broadcast_recipients_count": "Получателей: {count}",
        "admin_back_to_templates": "К выбору шаблона",
        "admin_template_delete": "Удалить шаблон",
        "admin_template_delete_confirm": "Удалить шаблон «{name}»?",
        "admin_template_deleted": "Шаблон удалён.",
        "admin_no_users": "Нет пользователей.",
        "admin_error": "Ошибка.",
        "admin_no_transactions": "Нет транзакций.",
        "admin_finance_title": "Финансовая статистика",
        "admin_finance_today": "Сегодня",
        "admin_finance_month": "Месяц",
        "admin_finance_total": "Всего",
        "admin_finance_turnover": "Оборот",
        "admin_finance_deposits": "Пополнения",
        "admin_finance_transactions": "Транзакций",
        "admin_finance_premium_active": "Активных Premium",
        "admin_stats_activity": "Активность (last_active_at)",
        "admin_stats_registrations": "Регистрации",
        "admin_stats_today": "Сегодня",
        "admin_stats_7d": "За 7 дней",
        "admin_stats_30d": "За 30 дней",
        "admin_referral_no_data": "Нет данных.",
        "admin_reply_failed": "Ошибка отправки.",
        "admin_logs_empty": "Записей нет.",
        "admin_balance_update_failed": "Ошибка обновления баланса.",
        "admin_template_not_found": "Шаблон не найден.",
        "admin_save_error": "Ошибка сохранения.",
        "admin_template_unnamed": "Без названия",
        "admin_history_title": "История транзакций",
        "admin_status_db_ok": "БД: ✅",
        "admin_status_db_fail": "БД: ❌",
        "admin_status_title": "Статус бота",
        "admin_status_redis_ok": "Redis: ✅",
        "admin_status_redis_fail": "Redis: ❌",
        "admin_status_ai_configured": "ИИ API: ключ задан",
        "admin_status_ai_not_configured": "ИИ API: не настроен",
        "admin_template_current": "текущее",

        # ===== SERVICE (AI) =====
        "service_prompt": "Отправьте:\n• ссылку на GitHub (репозиторий или файл) — анализ кода;\n• PDF — краткое резюме;\n• Excel — анализ таблицы;\n• скриншот — описание и разбор.\n\nИли напишите «Отмена».",
        "service_cancelled": "Сервис отменён.",
        "service_send_github_pdf_excel_photo": "Отправьте ссылку на GitHub, файл PDF, Excel или фото.",
        "service_processing": "Обрабатываю…",
        "service_github_failed": "Не удалось загрузить контент с GitHub. Проверьте ссылку.",
        "service_file_too_big": "Файл больше {mb} МБ. Уменьшите размер.",
        "service_download_failed": "Не удалось скачать файл.",
        "service_pdf_failed": "Не удалось извлечь текст из PDF.",
        "service_excel_failed": "Не удалось прочитать Excel.",
        "service_low_balance": "Недостаточно баланса. Пополните счёт или оформите Premium.",
        "service_retry": "Повторить",
        "notes_help": "Откройте заметки:\n• /note_new <заголовок> | <текст>\n• /note_list\n• /note_open <id>",

        # ===== REFERRAL =====
        "referral_invite": "Пригласите друзей и получайте {amount} на баланс за каждого.",
        "referral_link": "Ваша реферальная ссылка:",
        "referral_invite_btn": "Реферальная ссылка",
        "referral_count": "Приглашено",
        "referral_bonus_received": "По вашей ссылке зарегистрировался пользователь. На баланс начислено: {amount}.",
    },

    "en": {

        # ===== HERO =====
        "hero_title": "KycAI Multimodal Neural Network",
        "hero_sub": "Solve problems of any complexity.",
        "hero_cta_channel_text": "our news channel",
        "hero_cta_chat_text": "join the community chat",
        "hero_cta_template": "Subscribe to {channel_link} and {chat_link}.",
        "subscribe_required": "To use the bot, please subscribe to our channel.",
        "subscribe_button": "Subscribe to channel",

        # ===== MENU =====
        "profile": "Profile",
        "service": "Service",
        "balance": "Balance",
        "premium": "Premium",
        "notes": "Notes",
        "channel": "News channel",
        "chat": "Community chat",
        "support": "Technical support",
        "back": "Back",

        # ===== PROFILE =====
        "timezone": "Timezone",
        "language": "Language",
        "choose_timezone": "Select timezone",
        "choose_language": "Select language",
        "plan": "Plan",
        "notifications": "Notifications",
        "notifications_on": "On",
        "notifications_off": "Off",
        "notifications_toggle_off": "Turn off notifications",
        "notifications_toggle_on": "Turn on notifications",
        "notif_settings_title": "Notification settings",
        "notif_balance": "Balance & limits",
        "notif_premium": "Premium",
        "notif_promo": "News & promos",
        "notif_settings_hint": "Choose which notifications to receive.",
        "history_operations": "Transaction history",
        "history_empty": "No transactions yet.",

        # ===== ONBOARDING =====
        "onboarding_howto": "Use the menu to access the service, top up balance and Premium. Good luck!",
        "onboarding_skip": "Continue",

        # ===== ADMIN MAIN =====
        "admin_panel": "Admin panel",
        "admin_users": "Users",

        # ===== ADMIN FILTERS =====
        "admin_filter_all": "All",
        "admin_filter_premium": "Premium",
        "admin_filter_banned": "Banned",

        # ===== ADMIN ACTIONS =====
        "admin_search": "Search user",
        "admin_broadcast": "Broadcast",
        "admin_grant_premium": "Grant Premium",
        "admin_add_balance": "Add balance",
        "admin_ban_user": "Ban user",
        "admin_unban_user": "Unban user",

        # ===== ADMIN USER INFO =====
        "admin_user_not_found": "User not found",
        "admin_user_id": "User ID",
        "admin_username": "Username",
        "admin_balance": "Balance",
        "admin_subscription": "Subscription",
        "admin_language": "Language",
        "admin_timezone": "Timezone",
        "admin_banned": "Banned",

        # ===== ADMIN RESPONSES =====
        "admin_premium_granted": "Premium granted",
        "admin_user_banned": "User banned",
        "admin_user_unbanned": "User unbanned",
        "admin_enter_amount": "Enter amount",
        "admin_invalid_amount": "Invalid amount",
        "admin_balance_updated": "Balance updated",
        "admin_enter_user_id": "Enter user ID",
        "admin_search_hint": "Enter user ID or @username:",
        "admin_enter_broadcast": "Enter broadcast message",
        "cancel": "Cancel",
        "admin_confirm_ban": "Ban this user?",
        "admin_confirm_unban": "Unban this user?",
        "admin_confirm_premium": "Grant Premium for 30 days?",
        "admin_confirm_yes": "Yes",
        "tx_type_deposit": "Deposit",
        "tx_type_withdraw": "Withdraw",
        "tx_type_bonus": "Bonus",
        "tx_type_purchase": "Purchase",
        "tx_type_refund": "Refund",
        "tx_type_referral_bonus": "Referral bonus",
        "tx_type_admin_adjustment": "Admin adjustment",
        "admin_broadcast_sent": "Broadcast sent",
        "admin_broadcast_promo_note": "Only to users with «News & promos» notifications enabled.",
        "admin_reply": "Reply",
        "admin_enter_reply": "Enter message text to send to user:",
        "admin_reply_sent": "Message sent.",
        "admin_export_csv": "Download CSV",
        "admin_logs": "Admin logs",
        "admin_logs_user": "Actions for user",
        "admin_stats_users": "Users by period",
        "admin_stats_new_users": "New users",
        "admin_dashboard": "Dashboard",
        "admin_stats_total": "Total",
        "admin_dashboard_turnover": "Turnover today",
        "admin_dashboard_month": "month",
        "admin_dashboard_ai_7d": "AI requests (7d)",
        "admin_stats_conversion": "Premium conversion",
        "admin_referral_stats": "Referral stats",
        "admin_referral_top": "Top referrers",
        "admin_referral_count": "Invited",
        "admin_referral_bonus": "Bonus earned",
        "admin_broadcast_choose": "Choose a template or enter your own text",
        "admin_template_custom": "Enter custom text",
        "admin_template_add": "Add template",
        "admin_broadcast_preview": "Preview",
        "admin_broadcast_send_confirm": "Send",
        "admin_template_enter_name": "Enter template name",
        "admin_template_enter_body": "Enter template body",
        "admin_template_created": "Template added.",
        "admin_template_updated": "Template updated.",
        "admin_template_edit": "Edit template",
        "admin_export_templates": "Export templates",
        "admin_enter_password": "Enter admin password:",
        "admin_password_wrong": "Wrong password.",
        "admin_password_cancelled": "Login cancelled.",
        "admin_2fa_sent": "Confirmation code: <code>{code}</code>\nEnter it below (code valid 5 min).",
        "admin_2fa_expired": "Code expired. Log in again (/admin).",
        "admin_2fa_wrong": "Wrong code.",
        "admin_broadcast_too_long": "Broadcast text must not exceed 4096 characters.",
        "admin_broadcast_failed": "Failed to deliver",
        "admin_broadcast_send_me": "Send to me",
        "admin_broadcast_send_me_done": "Sent to your DM.",
        "admin_broadcast_send_me_failed": "Failed to send.",
        "admin_broadcast_schedule": "Schedule broadcast",
        "admin_broadcast_schedule_enter_time": "Enter run time (UTC): DD.MM.YYYY HH:MM",
        "admin_broadcast_scheduled": "Broadcast scheduled for {run_at}.",
        "admin_broadcast_schedule_invalid": "Invalid date or time in the past. Format: DD.MM.YYYY HH:MM (UTC)",
        "admin_broadcast_no_text": "No broadcast text.",
        "admin_broadcast_started": "Broadcast #{run_id} started.",
        "admin_broadcast_pause": "⏸ Pause",
        "admin_broadcast_resume": "▶ Resume",
        "admin_broadcast_stop": "❌ Stop",
        "admin_broadcast_paused": "Broadcast #{run_id} paused.",
        "admin_broadcast_paused_short": "Paused.",
        "admin_broadcast_resumed": "Broadcast #{run_id} resuming.",
        "admin_broadcast_resumed_short": "Resuming.",
        "admin_broadcast_stopping": "Stopping broadcast #{run_id}…",
        "admin_broadcast_stop_short": "Stopping…",
        "admin_broadcast_not_running": "Broadcast is not running.",
        "admin_broadcast_resume_failed": "Could not resume.",
        "broadcast_report_line": "Delivered: {sent} ({pct_sent}%) | Failed: {failed} ({pct_failed}%) | Blocked: {blocked} ({pct_blocked}%)",
        "broadcast_report_done": "✅ Done.",
        "broadcast_report_paused": "⏸ Paused. Tap «Resume» to continue.",
        "broadcast_report_stopped": "❌ Stopped.",
        "broadcast_report_auto_stopped": "⚠️ Broadcast #{run_id} auto-stopped: block rate {block_rate}% exceeded limit {limit}%.",
        "report_weekly_ai_title": "📊 Weekly report: AI requests (7 days)",
        "report_weekly_ai_github": "GitHub: {count}",
        "report_weekly_ai_pdf": "PDF: {count}",
        "report_weekly_ai_excel": "Excel: {count}",
        "report_weekly_ai_photo": "Photo: {count}",
        "report_weekly_ai_total": "Total: {total}",
        "admin_status": "Status",

        # ===== STATS =====
        "stats": "Statistics",
        "stats_new_users": "New users",

        # ===== ACCESS =====
        "access_denied": "Access denied.",
        "not_found": "User not found",
        "invalid_id": "Invalid ID",
        "coming_soon": "Coming soon.",
        "deposit_howto": "To top up your balance, contact support or an administrator.",
        "premium_benefits": "Premium: service requests without balance deduction, priority support.",
        "premium_howto": "To get Premium, contact support.",
        "balance_topped_up": "Your balance has been topped up by {amount}.",
        "admin_broadcast_recipients_count": "Recipients: {count}",
        "admin_back_to_templates": "Back to templates",
        "admin_template_delete": "Delete template",
        "admin_template_delete_confirm": "Delete template «{name}»?",
        "admin_template_deleted": "Template deleted.",
        "admin_no_users": "No users.",
        "admin_error": "Error.",
        "admin_no_transactions": "No transactions.",
        "admin_finance_title": "Financial statistics",
        "admin_finance_today": "Today",
        "admin_finance_month": "Month",
        "admin_finance_total": "Total",
        "admin_finance_turnover": "Turnover",
        "admin_finance_deposits": "Deposits",
        "admin_finance_transactions": "Transactions",
        "admin_finance_premium_active": "Active Premium",
        "admin_stats_activity": "Activity (last_active_at)",
        "admin_stats_registrations": "Registrations",
        "admin_stats_today": "Today",
        "admin_stats_7d": "Last 7 days",
        "admin_stats_30d": "Last 30 days",
        "admin_referral_no_data": "No data.",
        "admin_reply_failed": "Failed to send.",
        "admin_logs_empty": "No records.",
        "admin_balance_update_failed": "Failed to update balance.",
        "admin_template_not_found": "Template not found.",
        "admin_save_error": "Save error.",
        "admin_template_unnamed": "Unnamed",
        "admin_history_title": "Transaction history",
        "admin_status_db_ok": "DB: ✅",
        "admin_status_db_fail": "DB: ❌",
        "admin_status_title": "Bot status",
        "admin_status_redis_ok": "Redis: ✅",
        "admin_status_redis_fail": "Redis: ❌",
        "admin_status_ai_configured": "AI API: key set",
        "admin_status_ai_not_configured": "AI API: not configured",
        "admin_template_current": "current",

        # ===== SERVICE (AI) =====
        "service_prompt": "Send:\n• GitHub link (repo or file) — code analysis;\n• PDF — summary;\n• Excel — table analysis;\n• screenshot — description.\n\nOr type «Cancel».",
        "service_cancelled": "Service cancelled.",
        "service_send_github_pdf_excel_photo": "Send a GitHub link, PDF file, Excel file, or photo.",
        "service_processing": "Processing…",
        "service_github_failed": "Could not fetch content from GitHub. Check the link.",
        "service_file_too_big": "File is larger than {mb} MB. Reduce file size.",
        "service_download_failed": "Could not download file.",
        "service_pdf_failed": "Could not extract text from PDF.",
        "service_excel_failed": "Could not read Excel.",
        "service_low_balance": "Insufficient balance. Top up or get Premium.",
        "service_retry": "Retry",
        "notes_help": "Notes commands:\n• /note_new <title> | <text>\n• /note_list\n• /note_open <id>",

        # ===== REFERRAL =====
        "referral_invite": "Invite friends and get {amount} on your balance for each.",
        "referral_link": "Your referral link:",
        "referral_invite_btn": "Referral link",
        "referral_count": "Invited",
        "referral_bonus_received": "A user signed up via your link. {amount} added to your balance.",
    }
}


# ================= VALIDATION =================

def validate_translations():
    base_keys = set(TEXTS.get(DEFAULT_LANG, {}).keys())

    for lang, translations in TEXTS.items():
        keys = set(translations.keys())

        missing = base_keys - keys
        extra = keys - base_keys

        if missing:
            logger.warning(f"[i18n] Missing keys in '{lang}': {missing}")

        if extra:
            logger.warning(f"[i18n] Extra keys in '{lang}': {extra}")


# ================= CORE =================

def normalize_lang(lang: Optional[str]) -> str:
    if not lang:
        return DEFAULT_LANG
    return lang if lang in TEXTS else DEFAULT_LANG


def t(lang: Optional[str], key: str, **kwargs) -> str:
    lang = normalize_lang(lang)

    text = TEXTS.get(lang, {}).get(key)

    if text is None:
        logger.warning(f"[i18n] Missing key '{key}' for lang '{lang}'")
        text = TEXTS[DEFAULT_LANG].get(key, key)

    if kwargs:
        try:
            text = text.format(**kwargs)
        except Exception:
            logger.exception(f"[i18n] Format error for key '{key}'")

    return text


def get_hero_cta(lang: Optional[str]) -> str:
    """CTA с ссылками на канал и чат (URL из конфига)."""
    from app.config import Config
    lang = normalize_lang(lang)
    channel_text = TEXTS.get(lang, {}).get("hero_cta_channel_text") or TEXTS[DEFAULT_LANG].get("hero_cta_channel_text", "")
    chat_text = TEXTS.get(lang, {}).get("hero_cta_chat_text") or TEXTS[DEFAULT_LANG].get("hero_cta_chat_text", "")
    channel_link = f'<a href="https://t.me/{Config.NEWS_CHANNEL_USERNAME}">{channel_text}</a>'
    chat_link = f'<a href="{Config.CHAT_URL}">{chat_text}</a>'
    template = TEXTS.get(lang, {}).get("hero_cta_template") or TEXTS[DEFAULT_LANG].get("hero_cta_template", "")
    return template.format(channel_link=channel_link, chat_link=chat_link)


def get_menu_greeting(lang: Optional[str]) -> str:
    """Единое приветствие главного меню (заголовок + подзаголовок + CTA)."""
    lang = normalize_lang(lang)
    return f"<b>{t(lang, 'hero_title')}</b>\n\n{t(lang, 'hero_sub')}\n\n{get_hero_cta(lang)}"
