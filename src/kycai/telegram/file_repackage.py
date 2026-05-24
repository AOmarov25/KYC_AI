"""Detect "send the previous answer as a <format> file" follow-ups
and ship the cached assistant turn directly without spinning up the LLM.

Symmetrical to :mod:`kycai.telegram.coder_reply`'s pure-file repackage
shortcut for the ``/code`` flow — that one ships cached code blocks; this
one ships the most recent assistant text from the shared chat history,
re-rendered in the format the user asked for (docx / pdf / xlsx / etc.).

Triggered from the main message handler and the ``/ask`` / ``/think``
paths *before* the LLM is invoked. If the user prompt is essentially
"give me the last reply as <format>", we skip straight to the file
build and ``answer_document`` — no token spend, instant delivery.

Falls through silently when:

* the prompt isn't a pure repackage (still has substantive content);
* no cached assistant message exists yet (e.g. first turn);
* the cached message is empty or the build fails — caller proceeds
  with the normal LLM flow.
"""

from __future__ import annotations

import re
from typing import Any, Final

import structlog
from aiogram.types import BufferedInputFile, Message

from kycai.chat.history import load_history
from kycai.tools.file_builders import (
    SUPPORTED_FORMATS,
    FileBuildError,
    build_file,
)

log = structlog.get_logger(__name__)

# Cap on the prompt length we'll consider — beyond this the user is
# clearly typing a fresh question, not a four-word follow-up.
_MAX_PROMPT_LEN: Final[int] = 240

# Matches both the file-format keywords (extension or noun, case-
# insensitive) and the full-Russian/English phrasings users actually
# type. Keep this conservative — false positives would silently drop
# the LLM call for prompts that meant something different.

# Format → list of trigger tokens. The user-facing format string is
# the dict key; the alternation includes both the bare extension
# (``docx``) and full names (``ворд``, ``word``) plus genitive/
# accusative forms (``пдф``, ``пдфом``).
# Russian users routinely type the latin extension as Cyrillic
# transliteration (тхт / пдф / докс …). Without those aliases the
# repackage detector returns None and the prompt falls through to
# the LLM, which then hallucinates content into ``build_file``
# (operator report 2026-04-27: "Переделай в тхт" produced a 300-byte
# made-up file because the LLM saw an unrelated prior reply in
# compacted history and invented architecture text on top of it).
_FORMAT_ALIASES: Final[dict[str, tuple[str, ...]]] = {
    "docx": ("docx", "докс", "ворд", r"word(?:овский)?", "вордовск"),
    "pdf": ("pdf", "пдф"),
    "xlsx": ("xlsx", "икс эль ес икс", "excel", r"эксел(?:ь|евск)?", r"эксельк"),
    "pptx": ("pptx", r"powerpoint", r"презентац", r"поверпоинт", "ppt"),
    "epub": ("epub", "ибук", r"e?[- ]?book"),
    "odt": ("odt", "openoffice", "libreoffice"),
    "html": ("html", "htm", "хтмл"),
    "md": ("md", "markdown", r"маркдаун", r"эмди"),
    "txt": ("txt", "тхт", "тэхатэ", r"plain[- ]text", r"простой[ -]?текст"),
    "csv": ("csv", "цсв"),
    "json": ("json", "джейсон", "джсон"),
    "xml": ("xml", "иксэмэль"),
    "rtf": ("rtf", "ртф"),
}

# Verbs / particles that turn the prompt into "deliver the previous
# answer". Same family as coder_reply's _FILLER_RE so the symmetry
# stays familiar.
_REPACKAGE_VERB_RE: Final[re.Pattern[str]] = re.compile(
    r"\b("
    r"отправ(?:ь|ить|и)|"
    r"пришл(?:и|ите)|"
    r"сделай|"
    r"оформи(?:те)?|"
    r"переоформи|"
    r"сохрани(?:те)?|"
    r"упакуй|"
    r"переделай|"
    r"конверт(?:ируй)?|"
    r"send|deliver|format(?:ted)?|wrap|save|export|render"
    r")\b",
    re.IGNORECASE,
)

# Word forms that explicitly point at the previous reply.
_PREVIOUS_REF_RE: Final[re.Pattern[str]] = re.compile(
    r"\b("
    r"пред(?:ыдущий|ыдущ\w+)|"
    r"прошл\w+|"
    r"ответ|"
    r"это|этот|"
    r"previous|prior|last|this|that"
    r")\b",
    re.IGNORECASE,
)

# "as / в виде / в формате" connectors.
_AS_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(?:as|in)\b|\bв\s+(?:виде|формате)\b|\bкак\b",
    re.IGNORECASE,
)

# Prebuilt format-detection regex. One alternation covers all formats;
# the matched group is mapped back via ``_FORMAT_ALIASES``.
_FORMAT_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(" + "|".join(
        f"(?P<{fmt}>" + "|".join(aliases) + ")"
        for fmt, aliases in _FORMAT_ALIASES.items()
    ) + r")(?:\w*)\b",
    re.IGNORECASE,
)

# "Make a file" tokens — indicates intent even when no verb is present.
_FILE_NOUN_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(файл(?:ом|и|а|е|у)?|file|document|документ(?:ом|а|е|у)?)\b",
    re.IGNORECASE,
)

_FILENAME_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:filename|имя\s+файла|name\s+it|call\s+it|назови)\s*[:=]?\s*"
    r"([\w./\-]+(?:\.\w{1,6})?)",
    re.IGNORECASE,
)


def detect_repackage_intent(prompt: str) -> tuple[str | None, str | None]:
    """Return ``(format, filename_or_None)`` if *prompt* is a pure
    "send the last reply as <format>" follow-up, else ``(None, None)``.

    Strategy: the prompt must mention a target format AND signal a
    file delivery intent (verb + previous-reply marker, or a bare
    ``файлом`` noun). Anything substantive beyond those tokens means
    it's a fresh question — fall through.
    """
    text = (prompt or "").strip()
    if not text or len(text) > _MAX_PROMPT_LEN:
        return None, None

    fm = _FORMAT_RE.search(text)
    if not fm:
        return None, None

    # Pull the named group that actually matched — ``groupdict`` skips
    # ``None`` entries, so the first non-empty key is the format.
    fmt: str | None = None
    for k, v in fm.groupdict().items():
        if v:
            fmt = k
            break
    if fmt is None or fmt not in SUPPORTED_FORMATS:
        return None, None

    # Require at least one of: a repackage verb, a previous-reply
    # reference, an "as/в виде" connector, or a bare file noun. With
    # only a stray format word we'd misfire on prompts like "что такое
    # docx" — clearly a question, not a delivery request.
    has_signal = (
        _REPACKAGE_VERB_RE.search(text) is not None
        or _PREVIOUS_REF_RE.search(text) is not None
        or _AS_RE.search(text) is not None
        or _FILE_NOUN_RE.search(text) is not None
    )
    if not has_signal:
        return None, None

    # Residue check: strip everything we recognised; if the remainder
    # is more than a handful of characters, the user is asking
    # something *additional* and should go through the LLM.
    residue = _FORMAT_RE.sub(" ", text)
    residue = _REPACKAGE_VERB_RE.sub(" ", residue)
    residue = _PREVIOUS_REF_RE.sub(" ", residue)
    residue = _AS_RE.sub(" ", residue)
    residue = _FILE_NOUN_RE.sub(" ", residue)
    residue = _FILENAME_RE.sub(" ", residue)
    # Strip filler words from the coder_reply pattern family.
    residue = re.sub(
        r"\b(тот|этот|самый|теперь|сейчас|пожалуйста|давай|просто|"
        r"же|и|the|same|now|please|just|me|мне|in|to|"
        r"отформатированн\w*|formatted|красив\w*|nicely)\b",
        " ",
        residue,
        flags=re.IGNORECASE,
    )
    # Whitespace and lone punctuation is fine; printable-letter residue
    # is the disqualifier.
    letters = re.sub(r"[\s,.\-!?;:'\"()/\\]+", "", residue)
    if len(letters) > 8:
        return None, None

    custom_name: str | None = None
    name_match = _FILENAME_RE.search(text)
    if name_match:
        custom_name = name_match.group(1)
    return fmt, custom_name


async def _last_assistant_reply(redis: Any, tid: int) -> str | None:
    """Fetch the most recent assistant message from the shared chat
    history. Returns None on cache miss / empty content."""
    try:
        history = await load_history(redis, tid)
    except Exception as exc:  # noqa: BLE001
        log.warning("repackage.history_load_failed", tid=tid, error=str(exc))
        return None
    for msg in reversed(history or []):
        if msg.get("role") == "assistant":
            content = (msg.get("content") or "").strip()
            return content or None
    return None


async def repackage_last_reply(
    *,
    message: Message,
    redis: Any,
    tid: int,
    fmt: str,
    custom_name: str | None = None,
    source_text: str | None = None,
) -> bool:
    """Build and ship a cached assistant reply as a *fmt* file.

    By default sources the most recent assistant turn from chat history.
    When *source_text* is provided (e.g. the caller resolved a Telegram
    ``reply_to_message`` and passed its text), that wins — so a user
    replying to an OLDER bot message gets THAT message repackaged, not
    whatever happens to sit at ``history[-1]``.

    Returns True if the file was sent (caller should short-circuit and
    skip the LLM); False if there's no usable source or the build
    failed (caller proceeds with the normal flow).
    """
    if source_text and source_text.strip():
        last = source_text.strip()
    else:
        if redis is None:
            return False
        last = await _last_assistant_reply(redis, tid)
        if not last:
            return False

    # Spreadsheet formats need rows, not Markdown. If the last reply
    # has a Markdown table we'll let the builder's table parser pick
    # it up; otherwise fall back to dumping the prose into one cell so
    # the user at least gets something.
    rows: list[list[str]] | None = None
    if fmt in ("xlsx", "csv"):
        rows = _markdown_table_to_rows(last) or [[last]]

    filename = custom_name or f"answer.{fmt}"
    if not filename.lower().endswith(f".{fmt}"):
        # Strip whatever extension the user typed; we know the right one.
        stem = filename.rsplit(".", 1)[0] if "." in filename else filename
        filename = f"{stem}.{fmt}"

    try:
        if fmt in ("xlsx", "csv"):
            payload = build_file(fmt, rows=rows)
        else:
            payload = build_file(fmt, content=last, title=None)
    except FileBuildError as exc:
        log.warning(
            "repackage.build_failed", tid=tid, fmt=fmt, error=str(exc)
        )
        return False

    # 50 MB is the Telegram cloud cap (matches the executor); a docx
    # made from a normal LLM reply is way under, but log the case so
    # we know if a future prompt triggers it.
    if len(payload) > 50 * 1024 * 1024:
        try:
            await message.answer(
                "📄 Файл получился больше 50 MB — Telegram такие не "
                "доставляет. Попробуйте формат полегче (txt / md / csv)."
            )
        except Exception:  # noqa: BLE001
            pass
        return True   # we surfaced the failure to the user — treat as handled

    try:
        sent = await message.answer_document(
            BufferedInputFile(payload, filename=filename),
            caption=None,
        )
        # Cache so a follow-up "переделай в pdf" addressed to THIS
        # newly-sent document via Telegram's reply feature resolves
        # to the source we just shipped, not whatever ``history[-1]``
        # happens to be at that point.
        if redis is not None and sent is not None:
            from kycai.telegram.reply_cache import cache_assistant_message

            await cache_assistant_message(redis, tid, sent.message_id, last)
        return True
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "repackage.send_failed", tid=tid, fmt=fmt, error=str(exc)
        )
        return False


_TABLE_LINE_RE = re.compile(r"^\s*\|.+\|\s*$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}.*\|")


def _markdown_table_to_rows(text: str) -> list[list[str]] | None:
    """Extract the first Markdown-pipe table from *text* as rows.

    Returns ``None`` when no table is present so callers can fall back.
    """
    rows: list[list[str]] = []
    in_table = False
    for line in text.splitlines():
        if _TABLE_LINE_RE.match(line):
            if not in_table:
                in_table = True
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            rows.append(cells)
        elif in_table:
            break
    if len(rows) < 2:
        return None
    # Drop the separator row if present.
    if rows and _TABLE_SEP_RE.match("|".join(rows[1])):
        rows = [rows[0]] + rows[2:]
    return rows or None


__all__ = [
    "detect_repackage_intent",
    "repackage_last_reply",
]
