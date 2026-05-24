"""Unit tests for the Phase 18 context-prompt feature.

Covers:
* Cap enforcement on set_*_context
* format_for_prompt — empty, project-only, chat-only, both, ordering
* Imports + router wiring sanity

Repository CRUD is exercised by the live smoke after migration —
needs Postgres for the JOINs and the new columns.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from kycai.chats.context import (
    CONTEXT_PROMPT_MAX_CHARS,
    ContextPromptTooLong,
    format_for_prompt,
)


# ── format_for_prompt ──────────────────────────────────────────────────────


def test_format_returns_empty_when_both_inputs_empty() -> None:
    assert format_for_prompt(project_context=None, chat_context=None) == ""
    assert format_for_prompt(project_context="", chat_context="") == ""
    assert format_for_prompt(project_context="   ", chat_context="\n") == ""


def test_format_project_only() -> None:
    out = format_for_prompt(
        project_context="I write fantasy.", chat_context=None,
    )
    assert "PROJECT CONTEXT" in out
    assert "CHAT CONTEXT" not in out
    assert "fantasy" in out


def test_format_chat_only() -> None:
    out = format_for_prompt(
        project_context=None, chat_context="Be terse.",
    )
    assert "CHAT CONTEXT" in out
    assert "PROJECT CONTEXT" not in out
    assert "Be terse" in out


def test_format_both_project_first() -> None:
    out = format_for_prompt(
        project_context="P-block", chat_context="C-block",
    )
    p_idx = out.index("PROJECT CONTEXT")
    c_idx = out.index("CHAT CONTEXT")
    assert p_idx < c_idx, "project block must come before chat block"
    assert "P-block" in out
    assert "C-block" in out


def test_format_includes_lower_priority_marker() -> None:
    out = format_for_prompt(
        project_context="x", chat_context="y",
    )
    # Both blocks must telegraph their position in the priority
    # stack — below bot rules + /memory.
    assert "lower priority" in out or "lowest priority" in out
    # Chat context is now the lowest layer; the wording must say so.
    assert "lowest priority" in out


def test_format_strips_surrounding_whitespace() -> None:
    out = format_for_prompt(
        project_context="   text   \n",
        chat_context="\nother\n",
    )
    assert "   text   " not in out
    assert "text" in out
    assert "other" in out


# ── cap enforcement ───────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_set_chat_context_rejects_oversize() -> None:
    from kycai.chats.context import set_chat_context

    session = MagicMock()
    session.execute = AsyncMock()
    session.flush = AsyncMock()
    import uuid

    with pytest.raises(ContextPromptTooLong) as ei:
        await set_chat_context(
            session, uuid.uuid4(), "x" * (CONTEXT_PROMPT_MAX_CHARS + 1),
        )
    assert ei.value.current_size == CONTEXT_PROMPT_MAX_CHARS + 1
    assert ei.value.cap == CONTEXT_PROMPT_MAX_CHARS


@pytest.mark.asyncio
async def test_set_project_context_rejects_oversize() -> None:
    from kycai.chats.context import set_project_context

    session = MagicMock()
    session.execute = AsyncMock()
    session.flush = AsyncMock()
    import uuid

    with pytest.raises(ContextPromptTooLong):
        await set_project_context(
            session, uuid.uuid4(), "y" * 9999,
        )


@pytest.mark.asyncio
async def test_set_chat_context_empty_clears() -> None:
    """Empty / whitespace-only input is stored as None."""
    from kycai.chats.context import set_chat_context

    session = MagicMock()
    captured = {}

    async def _exec(stmt):
        # Capture the values dict from the update statement.
        captured["values"] = stmt.compile().params
        return MagicMock()

    session.execute = _exec
    session.flush = AsyncMock()

    import uuid
    out = await set_chat_context(session, uuid.uuid4(), "  \n  ")
    assert out == ""
    assert captured["values"]["context_prompt"] is None


# ── imports + router wiring ──────────────────────────────────────────────


def test_context_router_creates_cleanly() -> None:
    from kycai.telegram.context_commands import create_context_router

    router = create_context_router()
    assert router.name == "context"


def test_repository_helpers_importable() -> None:
    from kycai.chats.context import (
        clear_chat_context,
        clear_project_context,
        get_chat_context,
        get_project_context,
        resolve_for_user,
        set_chat_context,
        set_project_context,
    )

    assert all(
        callable(f) for f in (
            clear_chat_context, clear_project_context,
            get_chat_context, get_project_context,
            resolve_for_user, set_chat_context, set_project_context,
        )
    )


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
