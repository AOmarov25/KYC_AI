"""Unit tests for the Phase 15 user-memory feature.

Three layers:

* Cap enforcement (``set_memory`` / ``append_memory``) via the
  pure :class:`MemoryTooLong` raise paths.
* Prompt formatter — the wrapper that adds the
  ``USER PREFERENCES`` header.
* Empty-input semantics: setting "" or whitespace-only should
  clear the field, not store an empty string.

The DB-side calls are mocked at the SQLAlchemy boundary; we don't
spin up a real Postgres in unit tests.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from kycai.profile.memory import (
    MEMORY_MAX_CHARS,
    MemoryTooLong,
    append_memory,
    clear_memory,
    format_for_prompt,
    get_memory,
    set_memory,
)


# ── format_for_prompt ──────────────────────────────────────────────────────


def test_format_for_prompt_returns_empty_when_no_memory() -> None:
    assert format_for_prompt(None) == ""
    assert format_for_prompt("") == ""
    assert format_for_prompt("   \n\n  ") == ""


def test_format_for_prompt_wraps_with_user_preferences_header() -> None:
    out = format_for_prompt("I prefer terse answers in Russian.")
    assert "USER PREFERENCES" in out
    assert "lower priority" in out
    assert "I prefer terse answers" in out


def test_format_for_prompt_strips_surrounding_whitespace() -> None:
    out = format_for_prompt("   hello\n   ")
    # Leading/trailing whitespace gone, body preserved.
    assert "hello" in out
    assert not out.endswith("    \n")


# ── set_memory cap enforcement ─────────────────────────────────────────────


def _fake_session_for_profile(profile_obj: MagicMock | None) -> MagicMock:
    """Build an AsyncSession-shaped mock that returns *profile_obj*
    from a single-row SELECT."""
    session = MagicMock()
    result = MagicMock()
    result.scalar_one_or_none = MagicMock(return_value=profile_obj)
    session.execute = AsyncMock(return_value=result)
    session.flush = AsyncMock()
    return session


@pytest.mark.asyncio
async def test_set_memory_rejects_oversize() -> None:
    profile = MagicMock(user_memory=None)
    session = _fake_session_for_profile(profile)
    with pytest.raises(MemoryTooLong) as ei:
        await set_memory(session, telegram_id=1, text="x" * (MEMORY_MAX_CHARS + 1))
    assert ei.value.current_size == MEMORY_MAX_CHARS + 1
    assert ei.value.cap == MEMORY_MAX_CHARS


@pytest.mark.asyncio
async def test_set_memory_stores_value() -> None:
    profile = MagicMock(user_memory=None)
    session = _fake_session_for_profile(profile)
    out = await set_memory(session, telegram_id=1, text="be terse")
    assert out == "be terse"
    assert profile.user_memory == "be terse"


@pytest.mark.asyncio
async def test_set_memory_empty_clears() -> None:
    profile = MagicMock(user_memory="prior content")
    session = _fake_session_for_profile(profile)
    await set_memory(session, telegram_id=1, text="   \n  ")
    # Empty input -> stored as None to "clear" semantics.
    assert profile.user_memory is None


@pytest.mark.asyncio
async def test_set_memory_raises_when_no_profile() -> None:
    session = _fake_session_for_profile(None)
    with pytest.raises(RuntimeError):
        await set_memory(session, telegram_id=1, text="hi")


# ── get_memory ─────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_get_memory_returns_none_when_unset() -> None:
    profile = MagicMock(user_memory=None)
    session = _fake_session_for_profile(profile)
    assert await get_memory(session, telegram_id=1) is None


@pytest.mark.asyncio
async def test_get_memory_strips_whitespace() -> None:
    profile = MagicMock(user_memory="  hello  \n")
    session = _fake_session_for_profile(profile)
    assert await get_memory(session, telegram_id=1) == "hello"


@pytest.mark.asyncio
async def test_get_memory_no_profile_returns_none() -> None:
    session = _fake_session_for_profile(None)
    assert await get_memory(session, telegram_id=1) is None


# ── append_memory ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_append_memory_combines_with_newline() -> None:
    profile = MagicMock(user_memory="line one")
    session = _fake_session_for_profile(profile)
    out = await append_memory(session, telegram_id=1, fragment="line two")
    assert out == "line one\nline two"
    assert profile.user_memory == "line one\nline two"


@pytest.mark.asyncio
async def test_append_to_empty_acts_like_set() -> None:
    profile = MagicMock(user_memory=None)
    session = _fake_session_for_profile(profile)
    out = await append_memory(session, telegram_id=1, fragment="first")
    assert out == "first"
    assert profile.user_memory == "first"


@pytest.mark.asyncio
async def test_append_blank_fragment_is_noop() -> None:
    profile = MagicMock(user_memory="existing")
    session = _fake_session_for_profile(profile)
    out = await append_memory(session, telegram_id=1, fragment="   ")
    assert out == "existing"
    # No flush expected on no-op (existing remains).
    assert profile.user_memory == "existing"


@pytest.mark.asyncio
async def test_append_overflow_raises_too_long() -> None:
    profile = MagicMock(user_memory="x" * (MEMORY_MAX_CHARS - 5))
    session = _fake_session_for_profile(profile)
    with pytest.raises(MemoryTooLong):
        await append_memory(
            session, telegram_id=1, fragment="y" * 100,
        )


# ── clear_memory ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_clear_memory_sets_none() -> None:
    profile = MagicMock(user_memory="something")
    session = _fake_session_for_profile(profile)
    await clear_memory(session, telegram_id=1)
    assert profile.user_memory is None


@pytest.mark.asyncio
async def test_clear_memory_no_profile_is_noop() -> None:
    session = _fake_session_for_profile(None)
    # Must not raise — just a quiet no-op.
    await clear_memory(session, telegram_id=1)


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
