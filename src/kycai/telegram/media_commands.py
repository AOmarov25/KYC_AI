"""File & media handlers: documents (PDF/XLSX/TXT), photos, voice.

Registered *before* the main text fallback router so that ``F.document`` /
``F.photo`` / ``F.voice`` filters claim the message first.

Documents with extractable text are summarised through the agent loop at the
``reasoning`` role. Photos and voice messages currently decline politely —
vision and ASR are on the roadmap but not deployed yet.

When the user attaches a caption like "залей в облако" / "save to cloud"
/ "upload to cloud", the upload is routed to the user's encrypted Nextcloud
workspace (no extraction needed — supports binary formats like .db / .zip /
images that the summary path would refuse).
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Any, Final

import structlog
from aiogram import F, Router
from aiogram.enums import ChatAction
from aiogram.types import Message

from kycai.agents.agent_loop import handle_tooled_conversation
from kycai.llm.lite_client import BudgetExceededError
from kycai.llm.tenancy import get_user_key
from kycai.profile.service import get_or_create_user
from kycai.telegram.file_processing import dispatch_extract, is_supported_mime
from kycai.telegram.md_html import safe_send_html
from kycai.tools.attachment_stash import stash_attachment


# Caption phrasings that mean "stash this file in the user's cloud
# storage" rather than "summarise its contents". Conservative on
# purpose — we only fire when the intent is unambiguous; ambiguous
# captions fall through to the existing summary path.
log = structlog.get_logger(__name__)

# Hard ceilings so a malicious upload can't push us past Telegram's
# single-request download budget or blow the LLM context. The cloud
# Bot API caps ``getFile`` downloads at 20 MB; on a self-hosted local
# Bot API the ceiling is 2 GB. We accept up to 50 MB at the gate so
# users on a local Bot API can push real datasets through, while cloud
# users still get a clear error from the download path itself rather
# than being rejected up front for a 25 MB upload.
_MAX_DOCUMENT_BYTES: Final[int] = 50 * 1024 * 1024  # 50 MB
_MAX_VOICE_BYTES: Final[int] = 25 * 1024 * 1024  # 25 MB

_DOCUMENT_SYSTEM: Final[str] = (
    "Пользователь прислал файл вложением. Решение, что с ним делать, "
    "принимаешь ты — на основании подписи пользователя.\n"
    "\n"
    "Возможные действия:\n"
    "1. Резюмировать содержимое — если подписи нет, она пустая, "
    "или явно просит «о чём этот файл / расскажи / что внутри / "
    "summary». Дай 3–5 тезисов, отметь структурные особенности "
    "(таблицы, разделы, код) и предложи 2 уточняющих вопроса.\n"
    "2. Залить файл в облако пользователя — если в подписи есть "
    "«залей / сохрани / положи / загрузи / закинь / в облако / в "
    "хранилище / upload / save / put in cloud». Используй tool "
    "``cloud_save_attachment(attachment_ref=…, target_path=…)`` со "
    "ссылкой ``attachment_ref``, указанной в системном "
    "сообщении ниже. Если пользователь просит конкретное имя "
    "(«как report.pdf», «save as foo.docx») — передай его в "
    "``target_path``; иначе оставь target_path пустым, файл ляжет "
    "под оригинальным именем в корень.\n"
    "3. Сохранить как заметку (Phase 8 vault) — если просит «сохрани "
    "как заметку / в Obsidian / в notes». Используй "
    "``vault_create_note``.\n"
    "4. Положить в micro-sandbox — если просит «в sandbox / в "
    "/workspace / для запуска кода». Используй "
    "``micro_write``.\n"
    "5. Комбинировать действия — например «залей и сделай резюме» "
    "→ сначала ``cloud_save_attachment``, потом резюме в ответе.\n"
    "\n"
    "Если действие неясно из подписи — резюмируй и в конце "
    "перечисли альтернативы («могу также залить в облако / "
    "сохранить как заметку»). Язык ответа — как у пользователя."
)

_PHOTO_MESSAGE: Final[str] = (
    "🖼 Анализ изображений пока не включён в этом стеке "
    "(vision-модель на roadmap — Phase 9). "
    "Опишите содержимое текстом, и я помогу."
)

_VOICE_MESSAGE: Final[str] = (
    "🎤 Распознавание голоса пока не подключено "
    "(ASR на roadmap — отдельный этап). "
    "Напишите, пожалуйста, сообщением."
)


async def _typing_once(message: Message) -> None:
    with suppress(Exception):
        if message.bot is None:
            return
        await message.bot.send_chat_action(message.chat.id, ChatAction.TYPING)


async def _download_document(message: Message) -> bytes | None:
    """Download the Telegram document blob, returning bytes or None on failure."""
    doc = message.document
    if doc is None or message.bot is None:
        return None
    try:
        file = await message.bot.get_file(doc.file_id)
        buf = await message.bot.download_file(file.file_path)  # type: ignore[arg-type]
        if buf is None:
            return None
        if hasattr(buf, "read"):
            return buf.read()
        return bytes(buf)
    except Exception as exc:  # pragma: no cover - network path
        log.warning("document_download_failed", error=str(exc))
        return None


_EXTRACTED_TEXT_CHAR_BUDGET: Final[int] = 30_000


async def _route_document(
    *,
    tid: int,
    filename: str,
    mime: str | None,
    size_bytes: int,
    caption: str,
    extracted: str | None,
    attachment_ref: str | None,
    redis: Any,
    session_factory: Any,
) -> str:
    """Hand the upload to the agent loop. The LLM picks the action
    (summary / cloud / vault / sandbox / combo) from the caption,
    using ``cloud_save_attachment`` when it needs the raw blob.
    """
    plan = "free"
    try:
        async with session_factory() as session:
            user = await get_or_create_user(session, tid)
            api_key = await get_user_key(user)
            plan = (
                user.plan.value if hasattr(user.plan, "value") else str(user.plan)
            )
    except Exception as exc:
        log.warning("document_tenancy_failed", tid=tid, error=str(exc))
        api_key = None

    parts = [
        f"Пользователь прислал файл «{filename}» "
        f"(MIME: {mime or 'unknown'}, размер: {size_bytes} B).",
    ]
    if caption:
        parts.append(f"Подпись пользователя: «{caption}».")
    else:
        parts.append("Подписи нет.")
    if attachment_ref:
        parts.append(
            f"attachment_ref={attachment_ref} — передай это в "
            f"``cloud_save_attachment`` / ``vault_create_note`` / "
            f"``micro_write`` (если применимо)."
        )
    if extracted:
        snippet = extracted[:_EXTRACTED_TEXT_CHAR_BUDGET]
        truncated = " (обрезано)" if len(extracted) > _EXTRACTED_TEXT_CHAR_BUDGET else ""
        parts.append(f"Извлечённый текст{truncated}:\n\n{snippet}")
    else:
        parts.append(
            "Текст из файла извлечь не удалось (бинарь / "
            "неподдерживаемый формат). Резюмировать содержимое нечем — "
            "если пользователь не просит о другом действии, объясни "
            "это и предложи залить в облако."
        )
    prompt = "\n\n".join(parts)

    from kycai.config.settings import get_settings

    return await handle_tooled_conversation(
        f"tg:{tid}",
        prompt,
        role="reasoning",
        history=[],
        redis=redis,
        api_key=api_key,
        extra_system=_DOCUMENT_SYSTEM,
        session_factory=session_factory,
        settings=get_settings(),
        plan=plan,
    )


def create_media_router() -> Router:
    """Return the media/files router. Must be included BEFORE the main text router."""
    router = Router(name="media")

    @router.message(F.document)
    async def document_handler(
        message: Message,
        session_factory: Any,
        redis: Any,
        **_: Any,
    ) -> None:
        doc = message.document
        tid = message.from_user.id if message.from_user else 0
        if doc is None:
            return

        if doc.file_size and doc.file_size > _MAX_DOCUMENT_BYTES:
            await message.answer(
                f"📄 Документ слишком большой ({doc.file_size // (1024 * 1024)} MB). "
                f"Максимум — {_MAX_DOCUMENT_BYTES // (1024 * 1024)} MB."
            )
            return

        filename = doc.file_name or "upload"
        caption = (message.caption or "").strip()

        await _typing_once(message)

        blob = await _download_document(message)
        if blob is None:
            await message.answer(
                "📄 Не удалось скачать файл из Telegram. Повторите попытку."
            )
            return

        attachment_ref = await stash_attachment(
            redis,
            f"tg:{tid}",
            payload=blob,
            filename=filename,
            mime=doc.mime_type,
        )

        # Best-effort text extraction for the LLM context. Binary
        # blobs (.db / .zip / images / unsupported MIMEs) skip this
        # gracefully — the LLM can still upload via attachment_ref.
        extracted: str | None = None
        if is_supported_mime(doc.mime_type, filename):
            extracted_raw = await asyncio.to_thread(
                dispatch_extract, doc.mime_type, blob, filename
            )
            if extracted_raw:
                extracted = extracted_raw

        log.info(
            "document_received",
            tid=tid,
            filename=filename,
            mime=doc.mime_type,
            size_bytes=len(blob),
            extracted_chars=len(extracted) if extracted else 0,
            has_caption=bool(caption),
            attachment_ref=attachment_ref,
        )

        try:
            reply = await _route_document(
                tid=tid,
                filename=filename,
                mime=doc.mime_type,
                size_bytes=len(blob),
                caption=caption,
                extracted=extracted,
                attachment_ref=attachment_ref,
                redis=redis,
                session_factory=session_factory,
            )
        except BudgetExceededError:
            await message.answer(
                "⏱ Лимит токенов / запросов исчерпан. Лимит сбрасывается в 00:00 UTC."
            )
            return
        except Exception as exc:
            log.warning("document_routing_failed", tid=tid, error=str(exc))
            await message.answer("⚠️ Ошибка при обработке документа.")
            return

        if reply.strip():
            await safe_send_html(message.answer, reply)
        else:
            await message.answer(
                f"📄 Документ «{filename}» принят "
                f"({len(blob)} B). Задайте вопрос по содержимому "
                f"или попросите залить в облако."
            )

        # Drain any files the LLM built via ``build_file`` while
        # routing the upload (e.g. user attaches a CSV with
        # "переделай в xlsx" — agent calls build_file → file ships).
        with suppress(Exception):
            from kycai.telegram.ai_commands import _flush_pending_files

            await _flush_pending_files(message, redis, f"tg:{tid}")

    @router.message(F.photo)
    async def photo_handler(
        message: Message,
        session_factory: Any,
        redis: Any,
        **_: Any,
    ) -> None:
        # Phase G.2 — wired to kyc-ocr (PaddleOCR-VL-1.5).
        # Routes the largest photo size through OCR then feeds the
        # extracted text into the agent loop together with the caption.
        from kycai.telegram.ocr_handler import handle_photo_ocr
        await handle_photo_ocr(message, session_factory, redis)

    @router.message(F.voice)
    async def voice_handler(
        message: Message,
        session_factory: Any,
        redis: Any,
        **_: Any,
    ) -> None:
        # Phase G.2 — wired to kyc-asr (faster-whisper-large-v3-turbo).
        voice = message.voice
        if voice and voice.file_size and voice.file_size > _MAX_VOICE_BYTES:
            await message.answer("🎤 Голосовое сообщение слишком большое.")
            return
        from kycai.telegram.asr_handler import handle_voice_transcription
        await handle_voice_transcription(message, session_factory, redis)

    return router
