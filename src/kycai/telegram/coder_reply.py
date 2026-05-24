"""Multi-message split for the coder agent's final reply.

The /code flow has three logical chunks:

    intro  — one or two sentences setting up what was built
    code   — one or more fenced ```code blocks (each language separate)
    outro  — verification / install / caveats

Posting them as three Telegram messages keeps each readable in mobile
clients and lets the user copy code without grabbing surrounding prose.
The streaming bubble (held by ``StreamingEditor``) becomes the *intro*
message — a clean handoff with no duplicate text.

Long code blocks (>``_INLINE_CODE_LIMIT`` chars) and user-requested
"send as a file" turns are delivered as Telegram documents instead of
``<pre><code>`` text — keeps the chat readable on mobile and lets the
user save the artifact directly.

After every successful delivery we cache the (intro, blocks, outro)
tuple in Redis under ``coder:last_blocks:{tid}`` (1h TTL) so a
follow-up message like "теперь файлом" can repackage the same code
without spinning up the LLM again.
"""

from __future__ import annotations

import json
import re
from contextlib import suppress
from typing import Any

import structlog
from aiogram.types import BufferedInputFile

log = structlog.get_logger(__name__)


_CACHE_PREFIX = "coder:last_blocks:"
_CACHE_TTL_SEC = 3600  # 1 hour — long enough for a follow-up turn


_FENCE_RE = re.compile(
    r"```([A-Za-z0-9_+\-]*)\n(.*?)```",
    re.DOTALL,
)

# Below this many chars a code block is sent inline as <pre><code>.
# Above it, switch to file delivery so Telegram doesn't refuse and
# mobile clients keep the chat scrollable.
_INLINE_CODE_LIMIT: int = 3_500


# language → extension. Falls back to ``.txt``.
_LANG_EXT: dict[str, str] = {
    "python": "py",
    "py": "py",
    "javascript": "js",
    "js": "js",
    "typescript": "ts",
    "ts": "ts",
    "tsx": "tsx",
    "jsx": "jsx",
    "rust": "rs",
    "rs": "rs",
    "go": "go",
    "java": "java",
    "kotlin": "kt",
    "kt": "kt",
    "c": "c",
    "cpp": "cpp",
    "c++": "cpp",
    "h": "h",
    "hpp": "hpp",
    "csharp": "cs",
    "cs": "cs",
    "ruby": "rb",
    "rb": "rb",
    "php": "php",
    "swift": "swift",
    "scala": "scala",
    "elixir": "ex",
    "ex": "ex",
    "erlang": "erl",
    "haskell": "hs",
    "hs": "hs",
    "lua": "lua",
    "perl": "pl",
    "r": "r",
    "shell": "sh",
    "bash": "sh",
    "sh": "sh",
    "zsh": "sh",
    "powershell": "ps1",
    "ps1": "ps1",
    "html": "html",
    "css": "css",
    "scss": "scss",
    "json": "json",
    "jsonc": "jsonc",
    "yaml": "yaml",
    "yml": "yaml",
    "toml": "toml",
    "xml": "xml",
    "sql": "sql",
    "dockerfile": "Dockerfile",
    "make": "mk",
    "makefile": "Makefile",
    "tex": "tex",
    "md": "md",
    "markdown": "md",
}


# Heuristic: did the user ask for a file?
_FILE_REQUEST_RE = re.compile(
    r"\b("
    r"файл(?:ом|и|а|е|у)?|"
    r"в\s+файл|"
    r"as\s+(?:a\s+)?file|"
    r"send\s+(?:as\s+)?(?:a\s+)?file|"
    r"give\s+(?:me\s+)?(?:as\s+)?(?:a\s+)?file"
    r")\b",
    re.IGNORECASE,
)


# Heuristic: did the user request a specific filename?
# Matches "filename: foo.py", "имя файла foo.py", "назови foo.py", "name it foo.py", or "name it Dockerfile" (extension-less).
# The (?:\.\w+)? makes the dot+ext optional so Dockerfile / Makefile work.
_FILENAME_RE = re.compile(
    r"(?:"
    r"filename\s*[:=]\s*([\w./\-]+(?:\.\w+)?)"
    r"|"
    r"file\s*name\s*[:=]\s*([\w./\-]+(?:\.\w+)?)"
    r"|"
    r"имя\s+файла\s*[:=]?\s*([\w./\-]+(?:\.\w+)?)"
    r"|"
    r"назови\s+(?:файл\s+)?([\w./\-]+(?:\.\w+)?)"
    r"|"
    r"name\s+it\s+([\w./\-]+(?:\.\w+)?)"
    r"|"
    r"call\s+it\s+([\w./\-]+(?:\.\w+)?)"
    r"|"
    # save-style: "сохрани (в|как) foo.py" / "save (it)? (to|as|in)? api.py"
    r"сохрани(?:те)?\s+(?:в\s+|как\s+|в\s+файл\s+)?([\w./\-]+\.\w{1,6})"
    r"|"
    r"save\s+(?:it\s+)?(?:to\s+|as\s+|in\s+)?([\w./\-]+\.\w{1,6})"
    r")",
    re.IGNORECASE,
)


def detect_file_intent(prompt: str) -> tuple[bool, str | None]:
    """Inspect *prompt* for an explicit file-delivery hint.

    Returns ``(want_file, custom_name_or_None)``. ``want_file`` is True
    when the user mentioned a file or supplied a filename.
    """
    custom: str | None = None
    m = _FILENAME_RE.search(prompt)
    if m:
        for grp in m.groups():
            if grp:
                custom = grp
                break
    want = bool(m) or bool(_FILE_REQUEST_RE.search(prompt))
    return want, custom


# Words/phrases that turn a follow-up into a "pure file repackage" rather
# than a fresh coding task. Anything left after stripping these is the
# user's actual request — if the residue is empty (or trivially small)
# we know they're just asking for the previous code as a file.
_FILLER_RE = re.compile(
    r"\b("
    r"тот\s+же|тот|это|этот|тот\s+самый|"
    r"теперь|сейчас|пожалуйста|давай|просто|"
    r"the\s+same|same|previous|prev|now|please|just|"
    r"код|code|"
    r"пришли(?:те)?|сделай(?:те)?|сохрани(?:те)?|упакуй(?:те)?|оберни(?:те)?|заверни(?:те)?|отдай(?:те)?|"
    r"send|give|make|save|wrap|bundle|deliver|ship|"
    r"в|into|as|to|"
    r"мне|me"
    r")\b",
    re.IGNORECASE,
)


def is_pure_file_request(prompt: str) -> bool:
    """Return True iff *prompt* is essentially "the previous code as a file".

    Strategy: the prompt MUST contain a file-trigger; after stripping
    the trigger, the optional filename, and a small set of filler /
    connector words, the residue must be near-empty.

    Examples that match::

        "файлом"
        "теперь файлом"
        "пришли файлом, пожалуйста"
        "the same code as a file"
        "send it as a file"
        "filename: foo.py"
        "сохрани в server.py"

    Examples that do NOT match (keep the LLM in the loop)::

        "напиши quicksort и пришли файлом"
        "сделай сервер на flask файлом"
    """
    p = prompt.strip()
    if not p or len(p) > 200:
        return False
    has_bare_filename = bool(re.search(r"\b\w+\.\w{1,6}\b", p))
    if (
        not _FILE_REQUEST_RE.search(p)
        and not _FILENAME_RE.search(p)
        and not has_bare_filename
    ):
        return False
    residue = _FILE_REQUEST_RE.sub(" ", p)
    residue = _FILENAME_RE.sub(" ", residue)
    # Strip any remaining bare-filename tokens (foo.py / server.js / Dockerfile…)
    residue = re.sub(r"\b\w+\.\w{1,6}\b", " ", residue)
    residue = _FILLER_RE.sub(" ", residue)
    residue = re.sub(r"[\s,.\-!?;:'\"]+", "", residue)
    return len(residue) <= 4


# ── Redis cache helpers ──────────────────────────────────────────────────────


def _cache_key(tid: int) -> str:
    return f"{_CACHE_PREFIX}{tid}"


async def save_last_reply(
    redis: Any,
    tid: int,
    intro: str,
    blocks: list[tuple[str, str]],
    outro: str,
) -> None:
    """Persist the most recent (intro, blocks, outro) for *tid*."""
    if redis is None:
        return
    payload = json.dumps(
        {
            "intro": intro,
            "blocks": [{"lang": l, "body": b} for l, b in blocks],
            "outro": outro,
        },
        ensure_ascii=False,
    )
    try:
        await redis.set(_cache_key(tid), payload, ex=_CACHE_TTL_SEC)
    except Exception as exc:  # noqa: BLE001
        log.warning("coder_reply.cache.save_failed", tid=tid, error=str(exc))


async def load_last_reply(
    redis: Any, tid: int
) -> tuple[str, list[tuple[str, str]], str] | None:
    if redis is None:
        return None
    try:
        raw = await redis.get(_cache_key(tid))
    except Exception as exc:  # noqa: BLE001
        log.warning("coder_reply.cache.get_failed", tid=tid, error=str(exc))
        return None
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    blocks = [(b.get("lang", ""), b.get("body", "")) for b in data.get("blocks", [])]
    return (
        data.get("intro", ""),
        blocks,
        data.get("outro", ""),
    )


_EXTLESS_SPECIALS = {"dockerfile", "makefile", "rakefile", "gemfile"}


def filename_for(lang: str, index: int, custom: str | None) -> str:
    """Pick a sensible filename for code block *index*.

    *custom* (when present) is the user-supplied filename:

    - With an extension (``foo.py``) → used verbatim for the first
      block, suffixed ``foo_2.py`` for subsequent blocks.
    - Without an extension AND not a special extensionless name like
      ``Dockerfile`` → the language-derived extension is appended
      (``qs`` + python → ``qs.py``). This is the most common case
      when the user just says *"назови qs"*.
    - Recognised extensionless specials (Dockerfile, Makefile, …) are
      left as-is.

    *index* is the zero-based code-block index when there are multiple.
    """
    ext = _LANG_EXT.get((lang or "").lower(), "txt")

    if custom:
        base, dot, given_ext = custom.rpartition(".")
        has_ext = bool(dot) and bool(given_ext)
        is_extless_special = custom.lower() in _EXTLESS_SPECIALS

        if has_ext:
            return custom if index == 0 else f"{base}_{index + 1}.{given_ext}"
        if is_extless_special:
            return custom if index == 0 else f"{custom}.{index}"
        # No extension AND not a special name → append lang ext.
        return f"{custom}.{ext}" if index == 0 else f"{custom}_{index + 1}.{ext}"

    # Auto-named (no custom).
    if ext in ("Dockerfile", "Makefile"):
        return ext if index == 0 else f"{ext}.{index}"
    return "solution." + ext if index == 0 else f"solution_{index + 1}.{ext}"


def split_intro_code_outro(text: str) -> tuple[str, list[tuple[str, str]], str]:
    """Split *text* into (intro, [(lang, code), …], outro).

    A "code block" is anything between matching triple-backtick fences.
    Untyped fences (` ``` `) keep an empty language tag; we render them
    back as plain ``<pre>`` so Telegram doesn't try to highlight.
    """
    fences: list[tuple[str, str, int, int]] = []
    for m in _FENCE_RE.finditer(text):
        fences.append((m.group(1).strip(), m.group(2), m.start(), m.end()))
    if not fences:
        return text.strip(), [], ""

    intro = text[: fences[0][2]].strip()
    outro = text[fences[-1][3] :].strip()
    blocks = [(lang, body.strip("\n")) for lang, body, _, _ in fences]
    return intro, blocks, outro


def _format_code_html(lang: str, body: str) -> str:
    # Telegram supports <pre><code class="language-…"> for syntax tagging.
    safe = (
        body.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )
    if lang:
        return f'<pre><code class="language-{lang}">{safe}</code></pre>'
    return f"<pre>{safe}</pre>"


async def deliver_coder_reply(
    *,
    editor: Any,
    answer: str,
    chunk_limit: int,
    user_prompt: str = "",
    redis: Any = None,
    tid: int | None = None,
) -> None:
    """Post the final coder answer as up to three messages.

    1. Intro (replaces the streaming bubble — `editor.finalize(intro)`).
    2. Each code block:
         * inline ``<pre><code>`` if it fits AND the user did not ask
           for a file
         * else as a Telegram document (BufferedInputFile)
    3. Outro (regular markdown-rendered text).

    When the structure has only prose (no code fences), falls back to
    a single message to avoid an empty bubble.

    *user_prompt* is the original ``/code`` argv — scanned for explicit
    file-delivery requests and custom filenames.
    """
    intro, blocks, outro = split_intro_code_outro(answer)

    # Cache the parsed structure for follow-up "file please" turns —
    # see is_pure_file_request + redeliver_from_cache.
    if blocks and redis is not None and tid is not None:
        await save_last_reply(redis, tid, intro, blocks, outro)

    # Edge case: no code fences → single message via finalize.
    if not blocks:
        await editor.finalize(answer)
        return

    want_file, custom_name = detect_file_intent(user_prompt)

    # 1) intro → finalize the streaming bubble with intro text. If the
    #    intro is empty the editor's placeholder stays; replace with
    #    the first sentence of outro to avoid an "empty" bubble.
    intro_text = intro or "✅ Готово"
    await editor.finalize(intro_text)

    msg = editor._message

    # 2) code blocks — inline or file
    for idx, (lang, body) in enumerate(blocks):
        rendered = _format_code_html(lang, body)
        too_big = len(rendered) > _INLINE_CODE_LIMIT
        as_file = want_file or too_big
        if as_file:
            fname = filename_for(lang, idx, custom_name)
            payload = body.encode("utf-8")
            try:
                sent = await msg.answer_document(
                    BufferedInputFile(payload, filename=fname),
                    caption=(
                        f"<code>{fname}</code>"
                        + ("" if not too_big else " · большой блок → файл")
                    ),
                    parse_mode="HTML",
                )
                # Remember the body so a future reply-to-document
                # follow-up (e.g. "переделай в тхт") can resolve back
                # to the source instead of grabbing history[-1].
                if redis is not None and tid is not None and sent is not None:
                    from kycai.telegram.reply_cache import (
                        cache_assistant_message,
                    )

                    await cache_assistant_message(
                        redis, tid, sent.message_id, body
                    )
            except Exception as exc:  # noqa: BLE001
                log.warning(
                    "coder_reply.send_document_failed",
                    filename=fname,
                    error=str(exc),
                )
                # Fallback: split & send inline so user still sees code.
                for part in _split_code_for_telegram(body, chunk_limit, lang):
                    with suppress(Exception):
                        await msg.answer(
                            _format_code_html(lang, part),
                            parse_mode="HTML",
                        )
            continue

        # Inline path (fits and no file request).
        if len(rendered) <= chunk_limit:
            with suppress(Exception):
                await msg.answer(rendered, parse_mode="HTML")
            continue
        # Block fits the inline-cap (3500) but exceeds Telegram's hard
        # message cap (4000). Split on line boundaries.
        for part in _split_code_for_telegram(body, chunk_limit, lang):
            with suppress(Exception):
                await msg.answer(
                    _format_code_html(lang, part),
                    parse_mode="HTML",
                )

    # 3) outro
    if outro:
        from kycai.telegram.md_html import markdown_to_telegram_html

        try:
            html = markdown_to_telegram_html(outro)
            await msg.answer(html, parse_mode="HTML")
        except Exception:
            with suppress(Exception):
                await msg.answer(outro)


async def redeliver_from_cache(
    *,
    message: Any,
    redis: Any,
    tid: int,
    user_prompt: str,
    chunk_limit: int,
) -> bool:
    """Replay the last coder answer for *tid* as files.

    Returns True when a cached entry was found AND posted; False when
    there's nothing cached (caller should fall through to the normal
    LLM path). Works without a streaming bubble — just `message.answer`.
    """
    cached = await load_last_reply(redis, tid)
    if cached is None:
        return False
    intro, blocks, _outro = cached
    if not blocks:
        return False

    _want, custom_name = detect_file_intent(user_prompt)
    # Always force file delivery on this path; that's the whole point.
    confirm = "📦 Упаковал предыдущий код в файл."
    with suppress(Exception):
        await message.answer(confirm)

    for idx, (lang, body) in enumerate(blocks):
        fname = filename_for(lang, idx, custom_name)
        try:
            await message.answer_document(
                BufferedInputFile(body.encode("utf-8"), filename=fname),
                caption=f"<code>{fname}</code>",
                parse_mode="HTML",
            )
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "coder_reply.redeliver.failed",
                filename=fname,
                error=str(exc),
            )
            with suppress(Exception):
                await message.answer(
                    _format_code_html(lang, body),
                    parse_mode="HTML",
                )
    return True


def _split_code_for_telegram(
    body: str, chunk_limit: int, lang: str
) -> list[str]:
    """Split a single code block on line boundaries.

    Reserves ~40 chars for the ``<pre><code class="language-…">`` envelope
    that wraps each chunk.
    """
    envelope = 40 + len(lang)
    inner_cap = max(500, chunk_limit - envelope)
    parts: list[str] = []
    cur: list[str] = []
    cur_len = 0
    for line in body.split("\n"):
        line_len = len(line) + 1
        if cur_len + line_len > inner_cap and cur:
            parts.append("\n".join(cur))
            cur = [line]
            cur_len = line_len
        else:
            cur.append(line)
            cur_len += line_len
    if cur:
        parts.append("\n".join(cur))
    return parts
