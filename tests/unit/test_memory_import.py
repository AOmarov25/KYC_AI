"""Unit tests for the Phase 23 memory-import + smart compress.

Covers:
* All 5 providers registered, each with non-trivial prompt
* get_provider lookup (case insensitive)
* compress_to_fit short-circuits when input fits
* compress_to_fit final truncation when LLM is unavailable
* append_memory_smart: no-overflow happy path
* append_memory_smart: overflow triggers compression
* /memory help mentions import
"""

from __future__ import annotations

import inspect
from unittest.mock import AsyncMock, MagicMock

import pytest

from kycai.profile import memory as M
from kycai.profile.memory_import import (
    PROVIDERS,
    all_providers,
    get_provider,
)


# ── provider table ────────────────────────────────────────────────────────


def test_five_providers_registered() -> None:
    keys = [p.key for p in PROVIDERS]
    for expected in ("chatgpt", "claude", "deepseek", "gemini", "groq"):
        assert expected in keys, f"missing provider: {expected}"
    assert len(PROVIDERS) == 5


def test_provider_prompts_are_non_trivial() -> None:
    for prov in PROVIDERS:
        assert len(prov.prompt) >= 200, (
            f"prompt for {prov.key} is too short — likely a bug"
        )
        # Each prompt must steer toward portable export.
        assert any(
            kw in prov.prompt.lower()
            for kw in ("export", "memory", "memor", "запомнил", "знаешь")
        ), f"prompt for {prov.key} doesn't mention export/memory"


def test_each_prompt_caps_output() -> None:
    """All targets should explicitly cap output length so the
    response fits the /memory 4000-char ceiling."""
    for prov in PROVIDERS:
        assert "3500" in prov.prompt, (
            f"prompt for {prov.key} doesn't tell the AI to cap at 3500 chars"
        )


def test_get_provider_case_insensitive() -> None:
    assert get_provider("chatgpt") is not None
    assert get_provider("ChatGPT") is not None
    assert get_provider("  CLAUDE  ") is not None
    assert get_provider("nope") is None


def test_provider_buttons_have_emoji_label() -> None:
    """Each provider should ship with an emoji in its inline-button
    label so the picker is scannable."""
    for prov in PROVIDERS:
        assert any(
            ord(ch) > 0x2000 for ch in prov.label
        ), f"{prov.key} label has no emoji glyph"


# ── compress_to_fit ───────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_compress_short_circuits_when_input_fits() -> None:
    out = await M.compress_to_fit("hello", target_max_chars=100)
    assert out == "hello"


@pytest.mark.asyncio
async def test_compress_fallback_truncates_when_llm_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If handle_streaming raises, compress_to_fit must not blow
    up — it falls back to a hard truncate so the user is never
    blocked from saving."""

    async def fake_streaming(*a, **k):
        if False:
            yield ""
        raise RuntimeError("upstream down")

    monkeypatch.setattr(
        "kycai.llm.lite_client.handle_streaming", fake_streaming,
    )
    out = await M.compress_to_fit("X" * 5000, target_max_chars=100)
    assert len(out) <= 100
    assert out.endswith("…")


@pytest.mark.asyncio
async def test_compress_uses_compressed_when_llm_returns_smaller(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A successful one-shot compression should be returned
    verbatim if it fits."""
    async def fake_streaming(*a, **k):
        for chunk in ["small ", "compressed ", "result"]:
            yield chunk

    monkeypatch.setattr(
        "kycai.llm.lite_client.handle_streaming", fake_streaming,
    )
    out = await M.compress_to_fit("X" * 5000, target_max_chars=100)
    assert out == "small compressed result"


# ── append_memory_smart ───────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_append_smart_no_overflow_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When existing + fragment fits, no compression runs and the
    second tuple element is False."""
    profile = MagicMock(user_memory="existing")
    session = MagicMock()
    result_obj = MagicMock()
    result_obj.scalar_one_or_none = MagicMock(return_value=profile)
    session.execute = AsyncMock(return_value=result_obj)
    session.flush = AsyncMock()

    stored, compressed = await M.append_memory_smart(
        session, telegram_id=1, fragment="more",
    )
    assert stored == "existing\nmore"
    assert compressed is False
    assert profile.user_memory == "existing\nmore"


@pytest.mark.asyncio
async def test_append_smart_overflow_triggers_compression(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When the combined text overflows, compress_to_fit is
    invoked and the returned compressed text is stored. The flag
    in the return tuple must be True."""
    cap = M.MEMORY_MAX_CHARS

    profile = MagicMock(user_memory="A" * (cap - 100))
    session = MagicMock()
    result_obj = MagicMock()
    result_obj.scalar_one_or_none = MagicMock(return_value=profile)
    session.execute = AsyncMock(return_value=result_obj)
    session.flush = AsyncMock()

    async def fake_compress(text, *, target_max_chars, user_id, api_key):
        return text[: target_max_chars - 1]

    monkeypatch.setattr(M, "compress_to_fit", fake_compress)

    stored, compressed = await M.append_memory_smart(
        session, telegram_id=1, fragment="X" * 500,
    )
    assert compressed is True
    assert len(stored) <= cap


@pytest.mark.asyncio
async def test_append_smart_blank_fragment_is_noop() -> None:
    profile = MagicMock(user_memory="existing")
    session = MagicMock()
    result_obj = MagicMock()
    result_obj.scalar_one_or_none = MagicMock(return_value=profile)
    session.execute = AsyncMock(return_value=result_obj)

    stored, compressed = await M.append_memory_smart(
        session, telegram_id=1, fragment="   \n   ",
    )
    assert stored == "existing"
    assert compressed is False


# ── help text mentions import ─────────────────────────────────────────────


def test_memory_help_mentions_import() -> None:
    from kycai.telegram.memory_commands import _HELP

    assert "/memory import" in _HELP
    # Should mention the 5 providers somewhere.
    assert "ChatGPT" in _HELP or "Claude" in _HELP


def test_provider_keyboard_is_buildable() -> None:
    from kycai.telegram.memory_commands import _provider_keyboard

    kb = _provider_keyboard()
    # Flatten button list to count.
    flat = [btn for row in kb.inline_keyboard for btn in row]
    assert len(flat) == len(PROVIDERS) + 1   # 5 providers + cancel
    cancel = next(b for b in flat if "Отмена" in b.text)
    assert cancel.callback_data == "mem:imp:cancel"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
