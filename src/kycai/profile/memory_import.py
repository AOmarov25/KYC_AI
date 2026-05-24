"""Hard-coded prompts the user pastes into other AIs to extract
their stored memory and bring it back here. Phase 23.

Each prompt is targeted to the quirks of its destination model:

* **ChatGPT** — best with a numbered, label-prefixed list. Has a
  literal "Memory" feature; we ask the model to dump it.
* **Claude** — responds well to a clear role + step instruction.
  No formal long-term memory across sessions, but project /
  conversation history is reachable.
* **DeepSeek** — multilingual but defaults to drift toward Chinese
  if not pinned. We pin language to "user's source language" and
  cap output length explicitly.
* **Gemini** — likes explicit constraints and bullet structure.
* **Groq** — runs open models (Llama / Qwen / Mixtral). Plain
  reasoning prompt; compatible with whichever model the user
  picked.

All prompts target ≤ 3500 chars of output so the result fits the
``MEMORY_MAX_CHARS = 4000`` cap on /memory with a small buffer.
The user pastes the export back to the bot in a single message;
the import flow runs it through ``append_memory_smart`` which
compresses if the combined memory overflows.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final


@dataclass(frozen=True)
class ProviderInfo:
    key: str            # callback id, lowercase
    label: str          # button label
    prompt: str         # what the user pastes into the source AI


_COMMON_TAIL = (
    "\n\nReply ONLY with the export text, in MY language (auto-"
    "detect), as compact prose. No greeting, no commentary, no "
    "markdown headers. Cap: 3500 characters."
)


_CHATGPT_PROMPT = (
    "I'm migrating to a different AI assistant and need a clean "
    "export of EVERYTHING you have stored about me — memories, "
    "preferences, ongoing context, recurring topics, my role / "
    "background, communication style, projects you've helped me "
    "with, important facts and dates. Write it as a dense, "
    "numbered list:\n"
    "1. <category>: <facts>\n"
    "2. <category>: <facts>\n"
    "Group related items, don't pad, no apologies. If your "
    "Memory feature stores explicit entries, dump those verbatim "
    "first; then add anything else recurring across our chats."
    + _COMMON_TAIL
)


_CLAUDE_PROMPT = (
    "You are an export assistant. Your task right now is to "
    "produce a complete, dense summary of everything you know "
    "about me from our conversations: who I am, what I do, my "
    "preferences (style, language, depth of answers), recurring "
    "themes, projects in progress, important facts, "
    "constraints, and anything that would help a different "
    "assistant pick up where you left off without re-asking.\n"
    "Format: short paragraphs grouped by theme — Identity, "
    "Preferences, Active topics, Background, Misc. Be concrete "
    "(numbers, names, dates) where possible."
    + _COMMON_TAIL
)


_DEEPSEEK_PROMPT = (
    "Я переезжаю на другого ассистента. Мне нужен компактный "
    "экспорт ВСЕГО, что ты обо мне знаешь — личность, "
    "предпочтения, стиль ответов, проекты которые мы обсуждали, "
    "повторяющиеся темы, важные факты и даты. Группируй по "
    "разделам:\n"
    "[Identity] ...\n"
    "[Preferences] ...\n"
    "[Active topics] ...\n"
    "[Background] ...\n"
    "[Misc] ...\n"
    "Отвечай НА ТОМ ЯЗЫКЕ, на котором я обычно с тобой общаюсь "
    "(не переключайся на китайский или английский, если мы "
    "говорили на русском)."
    + _COMMON_TAIL
)


_GEMINI_PROMPT = (
    "Task: produce a portable memory export of everything you "
    "have stored about me, formatted for ingestion by another "
    "AI assistant.\n\n"
    "Constraints:\n"
    "- Group by category (Identity / Preferences / Active topics "
    "/ Background / Misc).\n"
    "- Each category: bullet list of concrete facts.\n"
    "- No greeting, no closing.\n"
    "- Plain text (no markdown headers, no bold).\n"
    "- Match my source language.\n"
    "- 3500 character ceiling — be dense.\n\n"
    "If you genuinely have no stored memory of me, reply with "
    "the literal string ``NO_MEMORY``."
)


_GROQ_PROMPT = (
    "Export everything you know about me from this conversation "
    "(and any prior context I shared) for migration to another "
    "AI. Output as compact prose grouped under five labels: "
    "Identity, Preferences, Active topics, Background, Misc. "
    "Keep facts concrete (names, dates, numbers). Match my "
    "source language. Skip preamble and closing remarks."
    + _COMMON_TAIL
)


PROVIDERS: Final[tuple[ProviderInfo, ...]] = (
    ProviderInfo(key="chatgpt", label="🤖 ChatGPT", prompt=_CHATGPT_PROMPT),
    ProviderInfo(key="claude", label="🪶 Claude", prompt=_CLAUDE_PROMPT),
    ProviderInfo(key="gemini", label="✦ Gemini", prompt=_GEMINI_PROMPT),
    ProviderInfo(key="deepseek", label="🐋 DeepSeek", prompt=_DEEPSEEK_PROMPT),
    ProviderInfo(key="groq", label="⚡ Groq", prompt=_GROQ_PROMPT),
)


_BY_KEY: Final[dict[str, ProviderInfo]] = {p.key: p for p in PROVIDERS}


def get_provider(key: str) -> ProviderInfo | None:
    return _BY_KEY.get((key or "").strip().lower())


def all_providers() -> tuple[ProviderInfo, ...]:
    return PROVIDERS


__all__ = [
    "PROVIDERS",
    "ProviderInfo",
    "all_providers",
    "get_provider",
]
