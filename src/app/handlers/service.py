"""Сервис: приём GitHub, PDF, Excel, скриншотов и анализ через ИИ."""
import html
import io
import logging
import re
from aiogram import Router, F
from aiogram.enums import ParseMode
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.fsm.context import FSMContext

from app.config import Config
from app.database import db
from app.database.db import get_user
from app.states.service import ServiceStates
from app.ui.i18n import t, get_menu_greeting
from app.ui.keyboards import main_menu_keyboard
from app.services.processors import (
    fetch_github_content,
    extract_pdf_text,
    extract_excel_text,
    is_github_url,
    SYSTEM_CODE,
    SYSTEM_PDF,
    SYSTEM_EXCEL,
    VISION_PROMPT,
)
from app.services import ai_client
from app.utils.fsm import is_cancel_phrase

router = Router()
logger = logging.getLogger(__name__)

MB = 1024 * 1024


async def _lang(user_id: int) -> str:
    user = await get_user(user_id)
    return (user.get("language") or "ru") if user else "ru"


def _limit_mb(size_bytes: int, max_mb: int) -> bool:
    return size_bytes <= max_mb * MB


def _retry_keyboard(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=t(lang, "service_retry"), callback_data="service:retry")]
    ])


async def _answer_markdown(message: Message, text: str) -> None:
    """Render common Markdown safely for Telegram HTML parse mode."""
    rendered = _markdown_to_telegram_html(text)
    try:
        await message.answer(rendered, parse_mode=ParseMode.HTML)
    except Exception:
        await message.answer(text, parse_mode=None)


def _markdown_to_telegram_html(text: str) -> str:
    source = (text or "").strip()
    if not source:
        return ""

    fence_pattern = re.compile(r"```([a-zA-Z0-9_+-]*)\n?(.*?)```", flags=re.DOTALL)
    code_blocks: list[str] = []

    def _store_block(match: re.Match[str]) -> str:
        lang = html.escape((match.group(1) or "").strip())
        body = html.escape((match.group(2) or "").strip("\n"))
        block = f"<pre><code class=\"language-{lang}\">{body}</code></pre>" if lang else f"<pre>{body}</pre>"
        code_blocks.append(block)
        return f"@@CODE_BLOCK_{len(code_blocks) - 1}@@"

    escaped = html.escape(fence_pattern.sub(_store_block, source))
    escaped = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", escaped)
    escaped = re.sub(r"\*\*([^\n*]+)\*\*", r"<b>\1</b>", escaped)
    escaped = re.sub(r"(?<!\*)\*([^\n*]+)\*(?!\*)", r"<i>\1</i>", escaped)
    escaped = re.sub(r"(?m)^#{1,6}\s+(.+)$", r"<b>\1</b>", escaped)

    for idx, block in enumerate(code_blocks):
        escaped = escaped.replace(f"@@CODE_BLOCK_{idx}@@", block)
    return escaped


@router.callback_query(F.data == "menu:use")
async def service_entry(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    if not callback.message:
        return
    user = await get_user(callback.from_user.id)
    if not user:
        return
    lang = user.get("language") or "ru"
    balance = float(user.get("balance") or 0)
    is_premium = user.get("subscription") in {"premium", "enterprise"}
    if balance <= 0 and not is_premium:
        await callback.message.answer(t(lang, "service_low_balance"))
        return
    await state.set_state(ServiceStates.waiting_input)
    cancel_markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=t(lang, "cancel"), callback_data="service:cancel")]
    ])
    await callback.message.answer(
        t(lang, "service_prompt"),
        reply_markup=cancel_markup,
    )


@router.callback_query(F.data == "service:cancel")
async def service_cancel(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    lang = await _lang(callback.from_user.id)
    if callback.message:
        await callback.message.edit_text(
            t(lang, "service_cancelled"),
            reply_markup=None,
        )
        await callback.message.answer(get_menu_greeting(lang), reply_markup=main_menu_keyboard(lang))
    await callback.answer()


@router.message(ServiceStates.waiting_input, F.text)
async def service_text(message: Message, state: FSMContext):
    if not message.text:
        return
    lang = await _lang(message.from_user.id)
    text = message.text.strip()

    if is_cancel_phrase(text):
        await state.clear()
        await message.answer(t(lang, "service_cancelled"), reply_markup=main_menu_keyboard(lang))
        return

    if not is_github_url(text):
        await message.answer(t(lang, "service_send_github_pdf_excel_photo"))
        return

    await state.update_data(service_last_type="github", service_last_url=text)
    await message.answer(t(lang, "service_processing"))
    content = await fetch_github_content(text)
    if not content:
        await message.answer(t(lang, "service_github_failed"), reply_markup=_retry_keyboard(lang))
        return
    result = await ai_client.chat(content[:100000], system_prompt=SYSTEM_CODE)
    await _answer_markdown(message, result)
    await db.log_ai_request(message.from_user.id, "github")
    await state.clear()


@router.message(ServiceStates.waiting_input, F.document)
async def service_document(message: Message, state: FSMContext):
    if not message.document:
        return
    doc = message.document
    file_name = (doc.file_name or "").lower()
    lang = await _lang(message.from_user.id)

    if doc.file_size and not _limit_mb(doc.file_size, Config.FILE_MAX_PDF_MB) and file_name.endswith(".pdf"):
        await message.answer(t(lang, "service_file_too_big").format(mb=Config.FILE_MAX_PDF_MB))
        return
    if doc.file_size and not _limit_mb(doc.file_size, Config.FILE_MAX_EXCEL_MB) and (
        file_name.endswith(".xlsx") or file_name.endswith(".xls")
    ):
        await message.answer(t(lang, "service_file_too_big").format(mb=Config.FILE_MAX_EXCEL_MB))
        return

    doc_type = "pdf" if file_name.endswith(".pdf") else ("excel" if (file_name.endswith(".xlsx") or file_name.endswith(".xls")) else None)
    await state.update_data(service_last_type=doc_type or "doc", service_last_file_id=doc.file_id)

    await message.answer(t(lang, "service_processing"))
    file = await message.bot.get_file(doc.file_id)
    data = await message.bot.download_file(file.file_path)
    if data is None:
        await message.answer(t(lang, "service_download_failed"), reply_markup=_retry_keyboard(lang))
        return
    raw = data.read()

    if file_name.endswith(".pdf"):
        text = extract_pdf_text(raw)
        if not text:
            await message.answer(t(lang, "service_pdf_failed"), reply_markup=_retry_keyboard(lang))
            return
        result = await ai_client.chat(text, system_prompt=SYSTEM_PDF)
        await _answer_markdown(message, result)
        await db.log_ai_request(message.from_user.id, "pdf")
    elif file_name.endswith(".xlsx") or file_name.endswith(".xls"):
        text = extract_excel_text(raw)
        if not text:
            await message.answer(t(lang, "service_excel_failed"), reply_markup=_retry_keyboard(lang))
            return
        result = await ai_client.chat(text, system_prompt=SYSTEM_EXCEL)
        await _answer_markdown(message, result)
        await db.log_ai_request(message.from_user.id, "excel")
    else:
        await message.answer(t(lang, "service_send_github_pdf_excel_photo"))
    await state.clear()


@router.message(ServiceStates.waiting_input, F.photo)
async def service_photo(message: Message, state: FSMContext):
    if not message.photo:
        return
    lang = await _lang(message.from_user.id)
    photo = message.photo[-1]
    if photo.file_size and not _limit_mb(photo.file_size, Config.FILE_MAX_IMAGE_MB):
        await message.answer(t(lang, "service_file_too_big").format(mb=Config.FILE_MAX_IMAGE_MB))
        return

    await state.update_data(service_last_type="photo", service_last_file_id=photo.file_id)
    await message.answer(t(lang, "service_processing"))
    file = await message.bot.get_file(photo.file_id)
    data = await message.bot.download_file(file.file_path)
    if data is None:
        await message.answer(t(lang, "service_download_failed"), reply_markup=_retry_keyboard(lang))
        return
    raw = data.read()
    result = await ai_client.chat_vision(raw, VISION_PROMPT)
    await message.answer(result)
    await db.log_ai_request(message.from_user.id, "photo")
    await state.clear()


@router.callback_query(F.data == "service:retry")
async def service_retry(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    if not callback.message:
        return
    data = await state.get_data()
    last_type = data.get("service_last_type")
    lang = await _lang(callback.from_user.id)
    bot = callback.bot

    if last_type == "github":
        url = data.get("service_last_url")
        if not url:
            await callback.message.answer(t(lang, "service_send_github_pdf_excel_photo"))
            return
        await callback.message.answer(t(lang, "service_processing"))
        content = await fetch_github_content(url)
        if not content:
            await callback.message.answer(t(lang, "service_github_failed"), reply_markup=_retry_keyboard(lang))
            return
        result = await ai_client.chat(content[:100000], system_prompt=SYSTEM_CODE)
        await _answer_markdown(callback.message, result)
        await db.log_ai_request(callback.from_user.id, "github")
        await state.clear()
        return

    if last_type in ("pdf", "excel", "doc"):
        file_id = data.get("service_last_file_id")
        if not file_id:
            await callback.message.answer(t(lang, "service_send_github_pdf_excel_photo"))
            return
        await callback.message.answer(t(lang, "service_processing"))
        file = await bot.get_file(file_id)
        data_io = await bot.download_file(file.file_path)
        if data_io is None:
            await callback.message.answer(t(lang, "service_download_failed"), reply_markup=_retry_keyboard(lang))
            return
        raw = data_io.read()
        if last_type == "pdf":
            text = extract_pdf_text(raw)
            if not text:
                await callback.message.answer(t(lang, "service_pdf_failed"), reply_markup=_retry_keyboard(lang))
                return
            result = await ai_client.chat(text, system_prompt=SYSTEM_PDF)
        else:
            text = extract_excel_text(raw)
            if not text:
                await callback.message.answer(t(lang, "service_excel_failed"), reply_markup=_retry_keyboard(lang))
                return
            result = await ai_client.chat(text, system_prompt=SYSTEM_EXCEL)
        await _answer_markdown(callback.message, result)
        await db.log_ai_request(
            callback.from_user.id,
            "pdf" if last_type == "pdf" else "excel",
        )
        await state.clear()
        return

    if last_type == "photo":
        file_id = data.get("service_last_file_id")
        if not file_id:
            await callback.message.answer(t(lang, "service_send_github_pdf_excel_photo"))
            return
        await callback.message.answer(t(lang, "service_processing"))
        file = await bot.get_file(file_id)
        data_io = await bot.download_file(file.file_path)
        if data_io is None:
            await callback.message.answer(t(lang, "service_download_failed"), reply_markup=_retry_keyboard(lang))
            return
        raw = data_io.read()
        result = await ai_client.chat_vision(raw, VISION_PROMPT)
        await _answer_markdown(callback.message, result)
        await db.log_ai_request(callback.from_user.id, "photo")
        await state.clear()
        return

    await callback.message.answer(t(lang, "service_send_github_pdf_excel_photo"))
