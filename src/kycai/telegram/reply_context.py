"""Resolve ``message.reply_to_message`` into something the agent loop
and file-repackage path can actually use.

Telegram's *Reply* feature is the user's primary way to say "I mean
THIS specific previous message". The bot used to ignore it entirely:

* file_repackage always pulled ``history[-1]`` and ignored which
  message the user pointed at, leading to the 2026-04-27 incident
  where a reply to ``document.md`` saying "переделай в txt"
  produced a 93-byte ``answer.txt`` containing the text of an
  unrelated prior LLM confirmation message;

* the LLM never saw the reply context at all, so it routinely
  hallucinated understanding ("Да, всё правильно, вы указываете
  на конкретное сообщение …") on questions like "ты видишь, на
  какое сообщение я отвечаю?".

This module fixes both ends with two small helpers:

``fetch_replied_document_text``
    Download the replied-to document via the Bot API and run it
    through ``dispatch_extract``. Used by handlers.py as the second
    fallback in repackage resolution (after reply_cache, before
    ``history[-1]``). Bounded by the same 50 MB ceiling as the
    inbound document handler.

``build_reply_context_prefix``
    Render a short, LLM-friendly preamble that names what the user
    replied to ("the bot's earlier text reply" / "the docx file
    foo.pdf"). Prepended to the user prompt on the agent-loop path
    so the model can answer reply-aware questions without inventing
    context.
"""

from __future__ import annotations

from typing import Any, Final

import structlog
from aiogram.types import Message

log = structlog.get_logger(__name__)

# Mirrors media_commands._MAX_DOCUMENT_BYTES — Telegram cloud Bot API
# caps getFile downloads at 20 MB and self-hosted at 2 GB; we keep
# the same 50 MB compromise as the upload path so a doc that came
# IN this bot can be fetched out for repackage too.
_MAX_FETCH_BYTES: Final[int] = 50 * 1024 * 1024

# Cap on the extracted text. The repackage path feeds this into
# build_file which has its own per-format ceiling, but bounding
# it here keeps Redis / memory cost bounded for the LLM-context
# injection path too.
_MAX_TEXT_BYTES: Final[int] = 200 * 1024


async def fetch_replied_document_text(message: Message) -> str | None:
    """If ``message.reply_to_message`` carries a document, download
    and extract its text. Returns ``None`` when there's no document,
    when the download fails, when the doc exceeds the 50 MB cap, or
    when the extractor can't handle the format (binary media etc.).
    """
    replied = message.reply_to_message
    if replied is None or replied.document is None or message.bot is None:
        return None
    doc = replied.document

    if doc.file_size and doc.file_size > _MAX_FETCH_BYTES:
        log.info(
            "reply_ctx.doc_too_large",
            file_id=doc.file_id,
            size=doc.file_size,
        )
        return None

    try:
        file = await message.bot.get_file(doc.file_id)
        buf = await message.bot.download_file(file.file_path)  # type: ignore[arg-type]
        if buf is None:
            return None
        if hasattr(buf, "read"):
            blob = buf.read()
        else:
            blob = bytes(buf)
    except Exception as exc:  # noqa: BLE001 — pragma: no cover (network)
        log.warning(
            "reply_ctx.download_failed",
            file_id=doc.file_id,
            error=str(exc),
        )
        return None

    # Reuse the upload-path extractor (handles md / txt / docx / pdf /
    # xlsx / json / csv / xml / html / zip / sqlite + plain-text
    # fallback for code/config/log files).
    from kycai.telegram.file_processing import dispatch_extract

    try:
        text = dispatch_extract(doc.mime_type, blob, doc.file_name)
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "reply_ctx.extract_failed",
            filename=doc.file_name,
            mime=doc.mime_type,
            error=str(exc),
        )
        return None

    if not text:
        return None
    return text[:_MAX_TEXT_BYTES]


def build_reply_context_prefix(replied: Message | None) -> str | None:
    """Render a short Russian preamble naming what the user replied
    to. Returns ``None`` when there's nothing useful to inject (no
    replied-to message, or it's an empty stub).

    Output is plain text, NOT inside system-prompt tags — it will be
    prepended to the user-turn content. Keep it short so the LLM
    spends its attention on the user's actual question.
    """
    if replied is None:
        return None

    is_bot = bool(replied.from_user and replied.from_user.is_bot)
    author = "ваше предыдущее сообщение" if is_bot else "его собственное сообщение"

    if replied.document is not None:
        fname = replied.document.file_name or "файл"
        mime = replied.document.mime_type or "binary"
        return (
            f"[Пользователь использовал Telegram «Ответить» на {author} — "
            f"файл «{fname}» ({mime}). Содержимое файла приведено ниже как "
            f"источник; вопрос пользователя относится именно к нему.]"
        )
    if replied.photo:
        return (
            f"[Пользователь использовал «Ответить» на {author} с фото — "
            f"вопрос пользователя относится к этому изображению.]"
        )
    if replied.voice:
        return (
            f"[Пользователь использовал «Ответить» на {author} с голосовым — "
            f"вопрос относится к нему.]"
        )

    text = (replied.text or replied.caption or "").strip()
    if not text:
        return None
    snippet = text if len(text) <= 600 else text[:600] + "…"
    return (
        f"[Пользователь использовал Telegram «Ответить» на {author}: "
        f"«{snippet}». Его новый запрос относится именно к этому сообщению.]"
    )


__all__ = [
    "fetch_replied_document_text",
    "build_reply_context_prefix",
]
