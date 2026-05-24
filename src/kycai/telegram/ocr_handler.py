"""Phase G.2 — Telegram photo handler routed through kyc-ocr.

When the user attaches a photo to a chat (with or without caption),
this handler:
  1. Checks per-tier ``ocr`` quota (TOOLS_QUOTA_MATRIX).
  2. Downloads the largest photo size (Telegram returns 4-5 sizes
     scaled to thumbnail / 320 / 800 / 1280 / original).
  3. Encodes as base64 data URI and sends to ``kyc-ocr`` (PaddleOCR-VL-1.5)
     via the OpenAI-compatible vision API.
  4. Feeds the extracted text + caption into ``handle_tooled_conversation``
     so the user gets a contextual response (summary / analysis / answer
     to caption-as-question).

OCR runs on local PaddleOCR-VL — zero cloud cost. Free-tier users get
10/day, pro 200/day, enterprise unlimited (per
``TOOLS_QUOTA_MATRIX``). Free-tier overflow shows a polite cap message.

Model is reachable inside the kus-internal docker network at
``http://kyc-ocr:8086/v1`` — the OpenAI client points there.

EPHEMERALITY (operator concern 2026-04-27): no user image is ever
persisted. The bot reads Telegram bytes into memory (BytesIO from
aiogram's ``download_file``), base64-encodes them inline in the
HTTPS request body to kyc-ocr, and the bytes are released for GC
once the request completes. The vLLM-side OCR container processes
images in GPU memory only — no disk write. Per-message ceiling
``_MAX_PHOTO_BYTES = 8 MB`` plus per-day quota above bound any
abuse vector.
"""

from __future__ import annotations

import asyncio
import base64
import logging
from contextlib import suppress
from typing import Any

from aiogram.enums import ChatAction
from aiogram.types import Message
from httpx import Timeout
from openai import AsyncOpenAI

from kycai.agents.agent_loop import handle_tooled_conversation
from kycai.config.plans import get_plan
from kycai.config.settings import get_settings
from kycai.db.queries import get_user_plan
from kycai.llm.tenancy import get_user_key
from kycai.profile.service import get_or_create_user
from kycai.security.quotas import (
    ToolQuotaError,
    increment_tool_usage,
    peek_tool_quota,
)


log = logging.getLogger(__name__)

# OCR endpoint inside the docker network. No external bind.
_OCR_BASE_URL = "http://kyc-ocr:8086/v1"
_OCR_MODEL = "kus-ocr"

# Hard ceiling on photo size to keep the OCR turn bounded. Telegram
# photos are typically <3 MB; we accept up to 8 MB at the gate to
# leave room for high-resolution document scans the user may forward.
_MAX_PHOTO_BYTES: int = 8 * 1024 * 1024

_DEFAULT_OCR_PROMPT = (
    # Text-extraction only. PaddleOCR-VL is a vision-language model;
    # the guard rails below mirror Claude image_reminder + OpenAI
    # image-safety (OCR of PII like IDs / cards is allowed; describing
    # people, identifying individuals, or inferring demographics is not).
    "Task: OCR. Extract ALL readable text from this image, verbatim. "
    "Preserve the original layout where reasonable. Render tables as "
    "Markdown tables. Render formulas as inline LaTeX.\n"
    "\n"
    "STRICT RULES:\n"
    "- Output ONLY the extracted text. No commentary, no preamble.\n"
    "- Do NOT describe the image, scenery, or visual style.\n"
    "- Do NOT identify, name, or guess at people in the image; do NOT "
    "infer ethnicity, gender, age, profession, or other demographics.\n"
    "- Do NOT comment on bodies, faces, or attractiveness.\n"
    "- Transcribing IDs, receipts, cards, signs, screenshots, or "
    "other documents IS allowed and expected — that is the task.\n"
    "- If the image has no readable text, reply with EXACTLY: "
    "NO_TEXT_FOUND"
)


async def _typing(message: Message) -> None:
    with suppress(Exception):
        if message.bot is None:
            return
        await message.bot.send_chat_action(message.chat.id, ChatAction.TYPING)


async def _download_photo(message: Message) -> bytes | None:
    """Download the largest available photo size (Telegram returns
    multiple). Returns raw bytes or None on failure."""
    if not message.photo or message.bot is None:
        return None
    photo = message.photo[-1]  # last = largest
    if photo.file_size and photo.file_size > _MAX_PHOTO_BYTES:
        log.warning(
            "ocr_handler.photo_too_large",
            size=photo.file_size,
            max_bytes=_MAX_PHOTO_BYTES,
        )
        return None
    try:
        file = await message.bot.get_file(photo.file_id)
        buf = await message.bot.download_file(file.file_path)  # type: ignore[arg-type]
        if buf is None:
            return None
        if hasattr(buf, "read"):
            return buf.read()
        return bytes(buf)
    except Exception as exc:  # noqa: BLE001 — pragma: no cover (network)
        log.warning("ocr_handler.download_failed", error=str(exc))
        return None


async def _run_ocr(image_bytes: bytes, prompt: str = _DEFAULT_OCR_PROMPT) -> str:
    """Send the image to kyc-ocr and return the extracted text."""
    b64 = base64.b64encode(image_bytes).decode("ascii")
    client = AsyncOpenAI(
        base_url=_OCR_BASE_URL,
        api_key="dummy",  # vLLM runs without auth on internal network
        timeout=Timeout(connect=5.0, read=120.0, write=10.0, pool=5.0),
        max_retries=1,
    )
    resp = await client.chat.completions.create(
        model=_OCR_MODEL,
        messages=[
            {
                "role": "user",
                "content": [
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{b64}"},
                    },
                    {"type": "text", "text": prompt},
                ],
            }
        ],
        max_tokens=4096,
        temperature=0.0,
    )
    text = (resp.choices[0].message.content or "").strip()
    return text


async def handle_photo_ocr(
    message: Message,
    session_factory: Any,
    redis: Any,
) -> None:
    """Telegram F.photo handler: OCR → feed extracted text + caption
    into the agent loop. Best-effort throughout; any failure surfaces
    a friendly fallback rather than crashing the chat turn."""
    if message.from_user is None:
        return
    tid: int = message.from_user.id
    caption: str = (message.caption or "").strip()

    # 1. Resolve plan + quota
    try:
        async with session_factory() as session:
            plan = await get_user_plan(session, redis, tid)
    except Exception as exc:  # noqa: BLE001
        log.warning("ocr_handler.plan_lookup_failed", tid=tid, error=str(exc))
        plan = "free"

    try:
        await peek_tool_quota(redis, tid, "ocr", plan=plan)
    except ToolQuotaError as exc:
        await message.answer(
            "🖼 Дневной лимит распознавания изображений исчерпан "
            f"(<code>{exc}</code>). Лимит сбрасывается в 00:00 UTC.",
            parse_mode="HTML",
        )
        return

    # 2. Download photo
    await _typing(message)
    image_bytes = await _download_photo(message)
    if image_bytes is None:
        await message.answer("🖼 Не удалось загрузить изображение.")
        return

    # 3. Run OCR
    try:
        ocr_text = await _run_ocr(image_bytes)
    except Exception as exc:  # noqa: BLE001
        log.warning("ocr_handler.ocr_failed", tid=tid, error=str(exc))
        await message.answer(
            "🖼 Не удалось распознать изображение. Попробуйте чуть позже."
        )
        return

    await increment_tool_usage(redis, tid, "ocr", plan=plan)

    if not ocr_text or ocr_text == "NO_TEXT_FOUND":
        await message.answer(
            "🖼 На изображении не удалось распознать текст. "
            "Если это нужно — пришлите фото в более высоком разрешении "
            "или опишите содержимое текстом."
        )
        return

    # 4. If caption is empty, just return the OCR result.
    if not caption:
        if len(ocr_text) > 3500:
            ocr_text = ocr_text[:3500] + "\n…(обрезано)"
        await message.answer(f"🖼 Распознанный текст:\n\n<code>{_html_escape(ocr_text)}</code>",
                             parse_mode="HTML")
        return

    # 5. Caption present — feed both into the agent loop so the user
    # gets a contextual reply ("summarise", "translate", "answer the
    # question on the receipt", etc.).
    s = get_settings()
    api_key = None
    user_id = f"tg:{tid}"
    try:
        async with session_factory() as session:
            user = await get_or_create_user(session, tid)
            api_key = await get_user_key(user)
    except Exception as exc:  # noqa: BLE001
        log.warning("ocr_handler.tenancy_failed", tid=tid, error=str(exc))

    # Pattern mirrors how leaked vision-enabled assistants pass OCR
    # output to the downstream model: explicit provenance + caveat
    # that the text comes from machine OCR (so the LLM doesn't quote
    # mangled fragments verbatim) + the user's actual question last.
    prompt = (
        "Пользователь прислал изображение. Текст извлечён машинным OCR "
        "(PaddleOCR-VL) — могут быть мелкие ошибки распознавания, "
        "опечатки в редких символах и неточности в таблицах. Считай "
        "текст источником, но не цитируй сомнительные фрагменты "
        "буквально.\n\n"
        f"```ocr\n{ocr_text[:8000]}\n```\n\n"
        f"Запрос пользователя к этому изображению: {caption}"
    )

    # Wire StreamingEditor so the agent loop's progress phases reach
    # Telegram (parity with the text handler at handlers.py:443-464).
    from kycai.telegram.streaming import StreamingEditor

    editor = StreamingEditor(message)
    await editor.start()

    try:
        answer = await handle_tooled_conversation(
            user_id,
            prompt,
            role="reasoning",
            history=[],
            redis=redis,
            api_key=api_key,
            progress_cb=editor.on_progress,
            delta_cb=editor.on_delta,
            session_factory=session_factory,
            settings=s,
            plan=plan,
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("ocr_handler.agent_loop_failed", tid=tid, error=str(exc))
        await editor.finalize(
            f"🖼 Распознанный текст:\n\n<code>{_html_escape(ocr_text[:3500])}</code>"
        )
        return

    if answer:
        from kycai.telegram.coder_reply import deliver_coder_reply

        await deliver_coder_reply(
            editor=editor,
            answer=answer,
            chunk_limit=4_000,
            user_prompt=caption,
            redis=redis,
            tid=tid,
        )
    else:
        await editor.finalize("⚠️ Пустой ответ от модели.")


def _html_escape(s: str) -> str:
    return (
        s.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


__all__ = ["handle_photo_ocr"]
