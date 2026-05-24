"""Phase G.2 — Telegram voice handler routed through kyc-asr.

Voice messages from Telegram arrive as Opus-encoded .ogg files.
This handler:
  1. Checks per-tier ``voice`` quota (TOOLS_QUOTA_MATRIX).
  2. Downloads the .ogg blob from Telegram.
  3. Posts it to ``kyc-asr`` /v1/audio/transcriptions endpoint
     (faster-whisper-large-v3-turbo INT8 — 99 langs incl. Russian).
  4. Feeds the transcript into ``handle_tooled_conversation`` so the
     user gets a normal bot reply, with the transcript header so they
     can see what was understood.

ASR runs on local faster-whisper container — zero cloud cost. Free
tier 5/day, pro 100/day, enterprise unlimited (per
``TOOLS_QUOTA_MATRIX``).

EPHEMERALITY (operator concern 2026-04-27): no user audio is ever
persisted to disk. Bot reads bytes into BytesIO via aiogram's
``download_file``, ships the raw bytes as multipart to kyc-asr, and
the in-memory blob is released for GC after the response arrives.
On the kyc-asr side, ``server.py`` writes to ``tempfile.NamedTemporary
File`` for the faster-whisper file API — and ``/tmp`` in the kyc-asr
container is mounted as **tmpfs** (RAM-backed, see
``docker-compose.models.v2.yml`` ``kyc-asr.tmpfs``). The unlink in
the ``finally`` block deletes the file after transcription; even
on a crash before unlink, the tmpfs evaporates with the container
boundary. No persistent state is created by either side.
"""

from __future__ import annotations

import logging
from contextlib import suppress
from typing import Any

import httpx
from aiogram.enums import ChatAction
from aiogram.types import Message

from kycai.agents.agent_loop import handle_tooled_conversation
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

# ASR endpoint inside the docker network. No external bind.
_ASR_URL = "http://kyc-asr:8000/v1/audio/transcriptions"

# Telegram Opus voice notes are very compact. 25 MB ceiling matches
# ``_MAX_VOICE_BYTES`` in media_commands.py.
_ASR_TIMEOUT_SECONDS: int = 120


async def _typing(message: Message) -> None:
    with suppress(Exception):
        if message.bot is None:
            return
        await message.bot.send_chat_action(message.chat.id, ChatAction.RECORD_VOICE)


async def _download_voice(message: Message) -> bytes | None:
    voice = message.voice
    if voice is None or message.bot is None:
        return None
    try:
        file = await message.bot.get_file(voice.file_id)
        buf = await message.bot.download_file(file.file_path)  # type: ignore[arg-type]
        if buf is None:
            return None
        if hasattr(buf, "read"):
            return buf.read()
        return bytes(buf)
    except Exception as exc:  # noqa: BLE001 — pragma: no cover (network)
        log.warning("asr_handler.download_failed", error=str(exc))
        return None


async def _transcribe(audio_bytes: bytes, language: str | None = None) -> str:
    """POST audio to kyc-asr; return transcript text."""
    files = {"file": ("voice.ogg", audio_bytes, "audio/ogg")}
    data: dict[str, str] = {"model": "whisper-1"}
    if language:
        data["language"] = language
    async with httpx.AsyncClient(timeout=_ASR_TIMEOUT_SECONDS) as client:
        resp = await client.post(_ASR_URL, files=files, data=data)
    if resp.status_code != 200:
        raise RuntimeError(
            f"asr.http_{resp.status_code}: {resp.text[:200]}"
        )
    body = resp.json()
    return (body.get("text") or "").strip()


def _detect_language_hint(message: Message) -> str | None:
    """Best-effort hint for whisper. Telegram doesn't expose locale on
    voice messages reliably, so we leave it None and let whisper detect.
    Override only if the user's profile pins a primary language.
    """
    return None


async def handle_voice_transcription(
    message: Message,
    session_factory: Any,
    redis: Any,
) -> None:
    """Telegram F.voice handler: Whisper → feed transcript into the
    agent loop. Failures degrade gracefully."""
    if message.from_user is None:
        return
    tid: int = message.from_user.id

    # 1. Plan + quota
    try:
        async with session_factory() as session:
            plan = await get_user_plan(session, redis, tid)
    except Exception as exc:  # noqa: BLE001
        log.warning("asr_handler.plan_lookup_failed", tid=tid, error=str(exc))
        plan = "free"

    try:
        await peek_tool_quota(redis, tid, "voice", plan=plan)
    except ToolQuotaError as exc:
        await message.answer(
            "🎤 Дневной лимит распознавания голоса исчерпан "
            f"(<code>{exc}</code>). Лимит сбрасывается в 00:00 UTC.",
            parse_mode="HTML",
        )
        return

    # 2. Download voice .ogg
    await _typing(message)
    audio = await _download_voice(message)
    if audio is None:
        await message.answer("🎤 Не удалось загрузить голосовое сообщение.")
        return

    # 3. Transcribe
    try:
        transcript = await _transcribe(audio, language=_detect_language_hint(message))
    except Exception as exc:  # noqa: BLE001
        log.warning("asr_handler.transcribe_failed", tid=tid, error=str(exc))
        await message.answer(
            "🎤 Не удалось распознать голос. Попробуйте записать ещё раз "
            "или напишите текстом."
        )
        return

    await increment_tool_usage(redis, tid, "voice", plan=plan)

    if not transcript:
        await message.answer(
            "🎤 Не услышал речи. Попробуйте записать ещё раз или "
            "напишите текстом."
        )
        return

    # 4. Show transcript so the user can confirm what we heard.
    if len(transcript) > 3000:
        shown = transcript[:3000] + "…"
    else:
        shown = transcript
    await message.answer(f"🎤 <i>Распознано:</i>\n<code>{_html_escape(shown)}</code>",
                         parse_mode="HTML")

    # 5. Feed transcript into agent loop as a normal user turn — with
    # the same StreamingEditor + progress_cb wiring that the text
    # handler uses (handlers.py:443-464). Without progress_cb the
    # agent_loop's phase emissions ("plan", "analyzing", "searching",
    # "running") have nowhere to go and the user sees only silence
    # until the final answer drops.
    s = get_settings()
    api_key = None
    user_id = f"tg:{tid}"
    try:
        async with session_factory() as session:
            user = await get_or_create_user(session, tid)
            api_key = await get_user_key(user)
    except Exception as exc:  # noqa: BLE001
        log.warning("asr_handler.tenancy_failed", tid=tid, error=str(exc))

    from kycai.telegram.streaming import StreamingEditor

    editor = StreamingEditor(message)
    await editor.start()

    try:
        answer = await handle_tooled_conversation(
            user_id,
            transcript,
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
        log.warning("asr_handler.agent_loop_failed", tid=tid, error=str(exc))
        await editor.finalize(
            "⚠️ Распознал голос, но сгенерировать ответ не удалось — "
            "попробуйте повторить."
        )
        return

    if answer:
        # Reuse the same coder-reply delivery as the text path so fenced
        # code blocks become attached files instead of inline noise.
        from kycai.telegram.coder_reply import deliver_coder_reply

        await deliver_coder_reply(
            editor=editor,
            answer=answer,
            chunk_limit=4_000,
            user_prompt=transcript,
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


__all__ = ["handle_voice_transcription"]
