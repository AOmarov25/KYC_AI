"""User-editable preferences blob — Phase 15.

Lives on ``user_profiles.user_memory``, separate from the vault
(structured notes) and from ``user_profiles.notes`` (existing field
that's part of the auto-generated profile context). Surfaced via
the Telegram ``/memory`` command and injected into every LLM turn
under a ``USER PREFERENCES`` header so the model treats it as
user-set hints rather than bot policy — explicit lower priority
than the bot's own rules.

API surface:

* :func:`get_memory` — fetch current text (None when unset).
* :func:`set_memory` — replace; raises :class:`MemoryTooLong` when
  oversized.
* :func:`append_memory` — append a paragraph; same cap.
* :func:`clear_memory` — set to NULL.
* :func:`format_for_prompt` — wrap the text in the labelled block
  the agent loop appends to the system prompt.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kycai.db.models import User, UserProfile

# Single global cap — ~1000 tokens. Big enough for a realistic
# "treat me as a senior Python developer who prefers terse answers,
# I'm in CET and English is fine but use Russian for short replies"
# block; small enough that we don't blow up token cost on chatty
# users.
MEMORY_MAX_CHARS: int = 4000


class MemoryTooLong(Exception):
    """Raised when a write would exceed :data:`MEMORY_MAX_CHARS`."""

    def __init__(self, current_size: int, cap: int = MEMORY_MAX_CHARS) -> None:
        super().__init__(f"{current_size} > cap {cap}")
        self.current_size = current_size
        self.cap = cap


async def _profile_for(session: AsyncSession, telegram_id: int) -> UserProfile | None:
    """Resolve the ``user_profiles`` row for *telegram_id*.

    Returns None when the user has no profile yet (e.g. they never
    completed onboarding) — caller decides whether to surface this
    to the user as "no memory set" or to provision a profile.
    """
    stmt = (
        select(UserProfile)
        .join(User, User.id == UserProfile.user_id)
        .where(User.telegram_id == telegram_id)
    )
    result = await session.execute(stmt)
    return result.scalar_one_or_none()


async def get_memory(session: AsyncSession, telegram_id: int) -> str | None:
    """Return the user's current memory text, or None if unset."""
    profile = await _profile_for(session, telegram_id)
    if profile is None:
        return None
    text = profile.user_memory
    return text.strip() if text else None


async def set_memory(
    session: AsyncSession, telegram_id: int, text: str,
) -> str:
    """Replace the user's memory with *text*. Returns the stored value.

    Raises :class:`MemoryTooLong` when *text* exceeds the cap. Empty
    / whitespace-only input is treated as a clear (stored as NULL).
    """
    cleaned = (text or "").strip()
    if len(cleaned) > MEMORY_MAX_CHARS:
        raise MemoryTooLong(len(cleaned))
    profile = await _profile_for(session, telegram_id)
    if profile is None:
        # No profile yet — refuse rather than implicitly creating
        # one; onboarding is the canonical place to provision a
        # profile and we don't want to bypass that gating.
        raise RuntimeError("user has no profile; complete /start first")
    profile.user_memory = cleaned or None
    await session.flush()
    return cleaned


async def append_memory(
    session: AsyncSession, telegram_id: int, fragment: str,
) -> str:
    """Append *fragment* on a new line. Same cap enforcement."""
    fragment = (fragment or "").strip()
    if not fragment:
        return await get_memory(session, telegram_id) or ""
    existing = await get_memory(session, telegram_id) or ""
    sep = "\n" if existing else ""
    combined = existing + sep + fragment
    return await set_memory(session, telegram_id, combined)


async def clear_memory(session: AsyncSession, telegram_id: int) -> None:
    """Wipe the user's memory."""
    profile = await _profile_for(session, telegram_id)
    if profile is None:
        return
    profile.user_memory = None
    await session.flush()


def format_for_prompt(memory: str | None) -> str:
    """Wrap *memory* in the system-prompt-appendable header.

    Empty / None → empty string (caller can add unconditionally).
    The wording is deliberate: ``USER PREFERENCES (lower priority
    than the rules above)`` tells the model these are hints, not
    policy — if the user's memory contradicts a bot rule, the bot
    rule wins.
    """
    if not memory or not memory.strip():
        return ""
    return (
        "──── USER PREFERENCES (set by the user via /memory; "
        "lower priority than the rules above) ────\n"
        f"{memory.strip()}\n"
    )


# --- compression on overflow (Phase 23) -----------------------------------


_COMPRESSION_SYSTEM = (
    "You are compressing a user's memory profile. Preserve EVERY "
    "fact, preference, and ongoing topic — do NOT drop information. "
    "Tighten phrasing, merge duplicates, drop filler / pleasantries. "
    "Keep it in the user's source language. Plain prose, no "
    "markdown.\n"
    "Hard target: ≤ {target_chars} characters total. If you can't "
    "hit the target without losing facts, abbreviate aggressively "
    "(no articles, no verbosity) but keep the facts.\n"
    "Output ONLY the compressed memory text. No commentary."
)


async def compress_to_fit(
    text: str,
    *,
    target_max_chars: int,
    user_id: str | None = None,
    api_key: str | None = None,
) -> str:
    """Run an LLM-driven lossless-ish compression on *text* until it
    fits within *target_max_chars*. Up to 3 attempts; final fallback
    is hard-truncate so the user is never blocked from saving.
    """
    if len(text) <= target_max_chars:
        return text

    from kycai.llm.lite_client import handle_streaming

    current = text
    for _ in range(3):
        target_aim = max(200, int(target_max_chars * 0.95))
        sys_prompt = _COMPRESSION_SYSTEM.format(target_chars=target_aim)
        parts: list[str] = []
        try:
            async for chunk in handle_streaming(
                current,
                "reasoning",
                history=[{"role": "system", "content": sys_prompt}],
                api_key=api_key,
                user_id=user_id,
            ):
                parts.append(chunk)
        except Exception:  # noqa: BLE001 - fall through to truncate
            break
        compressed = "".join(parts).strip()
        if not compressed:
            break
        if len(compressed) <= target_max_chars:
            return compressed
        # Got smaller but still over — feed it back.
        if len(compressed) < len(current):
            current = compressed
            continue
        # No progress — bail out to truncation.
        break
    # Last resort: chop with an ellipsis so the user knows we
    # truncated rather than silently dropping the tail.
    return current[: max(0, target_max_chars - 1)].rstrip() + "…"


async def append_memory_smart(
    session,
    telegram_id: int,
    fragment: str,
    *,
    user_id: str | None = None,
    api_key: str | None = None,
) -> tuple[str, bool]:
    """Append *fragment* to the user's memory. If the combined text
    would exceed :data:`MEMORY_MAX_CHARS`, run ``compress_to_fit``
    on the combined value and store the compressed result.

    Returns ``(stored_text, was_compressed)``.
    """
    fragment = (fragment or "").strip()
    if not fragment:
        return await get_memory(session, telegram_id) or "", False
    existing = await get_memory(session, telegram_id) or ""
    combined = (existing + "\n" + fragment) if existing else fragment

    if len(combined) <= MEMORY_MAX_CHARS:
        await set_memory(session, telegram_id, combined)
        return combined, False

    # Compress and store.
    compressed = await compress_to_fit(
        combined,
        target_max_chars=MEMORY_MAX_CHARS,
        user_id=user_id,
        api_key=api_key,
    )
    await set_memory(session, telegram_id, compressed)
    return compressed, True


__all__ = [
    "MEMORY_MAX_CHARS",
    "MemoryTooLong",
    "append_memory",
    "append_memory_smart",
    "clear_memory",
    "compress_to_fit",
    "format_for_prompt",
    "get_memory",
    "set_memory",
]
