"""Telegram /help and /privacy commands."""

from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

HELP_TEXT = """
<b>Команды KycAI</b>

/start — начать, онбординг
/status — ваш план и лимиты
/usage — статистика
/upgrade — тарифы и оплата
/feedback — отправить отзыв
/zeroclaw — персональный бот
/privacy — политика данных
/help — эта справка

<i>На базе Built with DigitalOcean AI — маршрутизатор Arch-Router-1.5B от Katanemo.</i>
"""

MANUAL_TEXT = """
<b>Мои возможности</b>

<b>Ежедневное использование:</b>
• <b>/ask</b> <i>вопрос</i> — авто-детект, при необходимости ищет в интернете
• <b>/search</b> <i>тема</i> — принудительный web-search
• <b>/code</b> <i>задача</i> — помощь с кодом (force coder)
• <b>/think</b> <i>вопрос</i> — разобрать сложную задачу (force reasoning + CoT)
• Обычный текст без команды — идёт как /ask

<b>Заметки и память:</b>
• <b>/note new</b> <i>заголовок | текст</i> — создать заметку
• <b>/note list</b> — список заметок
• <b>/note search</b> <i>запрос</i> — поиск по смыслу + ключевым словам
• <b>/note open</b> <i>id</i> — прочитать заметку
• Я запоминаю важное и ищу по смыслу — сам подтяну контекст при ответе

<b>Файлы:</b>
• Пришли PDF, Excel, TXT как документ — сделаю summary
• Фото/голос пока не обрабатываю, только текст и документы

<b>Сервис:</b>
• <b>/status</b> — твой тариф, лимиты, trial
• <b>/usage</b> — использование RPM / TPD за сегодня
• <b>/feedback</b> <i>текст</i> — отправить отзыв

<b>Подписка:</b>
• <b>/upgrade</b> / <b>/subscribe</b> — посмотреть тарифы
• <b>/api_key</b> — управление API-ключами (для публичного /api/v1)

<b>Можно писать как обычно — я сам пойму, что нужно.</b>
"""

PRIVACY_TEXT = """
<b>Политика конфиденциальности</b>

<b>Какие данные мы собираем:</b>
• Telegram ID и имя
• Текст сообщений (история чата)
• Профильные данные (если заполнены)

<b>Как храним:</b>
• Все данные на нашем сервере в РФ
• Токены зашифрованы (AES-256)
• Никакие данные НЕ передаются третьим лицам

<b>Ваши права:</b>
• Удаление данных: /delete_my_data
• Вопросы: /feedback

Мы соблюдаем 152-ФЗ о персональных данных.
"""


def create_info_router() -> Router:
    router = Router(name="info")

    @router.message(Command("help"))
    async def help_handler(message: Message) -> None:
        await message.answer(HELP_TEXT)

    @router.message(Command("manual"))
    async def manual_handler(message: Message) -> None:
        await message.answer(MANUAL_TEXT)

    @router.message(Command("privacy"))
    async def privacy_handler(message: Message) -> None:
        await message.answer(PRIVACY_TEXT)

    return router
