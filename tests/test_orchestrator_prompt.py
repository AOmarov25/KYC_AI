"""Unit tests for Orchestrator prompt building.

LLMClient is mocked — no network calls.
"""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest

from kycai.agents.orchestrator import (
    _MAX_PROFILE_CONTEXT,
    SYSTEM_CHAT,
    BotResponse,
    Orchestrator,
)

# ── fixtures ──────────────────────────────────────────────────────────────────


@pytest.fixture
def mock_client() -> MagicMock:
    client = MagicMock()
    client.chat = AsyncMock(return_value="Mock LLM reply.")
    return client


@pytest.fixture
def orchestrator(mock_client: MagicMock) -> Orchestrator:
    return Orchestrator(client=mock_client)


# ── profile context ───────────────────────────────────────────────────────────


async def test_profile_context_included_in_prompt(
    orchestrator: Orchestrator, mock_client: MagicMock
) -> None:
    ctx = "User: Alice, goals: learn Python"
    await orchestrator.handle_text(1, uuid.uuid4(), "Привет", profile_context=ctx)

    call_args = mock_client.chat.call_args
    messages = call_args[0][0]
    system_msg = next(m for m in messages if m["role"] == "system")
    assert ctx in system_msg["content"]
    assert "[User context]" in system_msg["content"]


async def test_profile_context_clamped_to_800(
    orchestrator: Orchestrator, mock_client: MagicMock
) -> None:
    long_ctx = "x" * 2000  # way over limit
    await orchestrator.handle_text(1, uuid.uuid4(), "test", profile_context=long_ctx)

    call_args = mock_client.chat.call_args
    messages = call_args[0][0]
    system_msg = next(m for m in messages if m["role"] == "system")
    # The [User context] block should not contain more than _MAX_PROFILE_CONTEXT chars of ctx
    content = system_msg["content"]
    context_block = content.split("[User context]")[-1].strip()
    assert len(context_block) <= _MAX_PROFILE_CONTEXT


async def test_no_profile_context_no_user_context_section(
    orchestrator: Orchestrator, mock_client: MagicMock
) -> None:
    await orchestrator.handle_text(1, uuid.uuid4(), "Привет", profile_context="")

    call_args = mock_client.chat.call_args
    messages = call_args[0][0]
    system_msg = next(m for m in messages if m["role"] == "system")
    assert "[User context]" not in system_msg["content"]


# ── model role selection ──────────────────────────────────────────────────────


async def test_chat_message_uses_chat_system_prompt(
    orchestrator: Orchestrator, mock_client: MagicMock
) -> None:
    await orchestrator.handle_text(1, None, "Расскажи о погоде")

    call_args = mock_client.chat.call_args
    messages = call_args[0][0]
    system_msg = next(m for m in messages if m["role"] == "system")
    # SYSTEM_CHAT base text should be present
    assert SYSTEM_CHAT[:30] in system_msg["content"]


async def test_coder_message_uses_coder_system_prompt(
    orchestrator: Orchestrator, mock_client: MagicMock
) -> None:
    await orchestrator.handle_text(1, None, "```python\nTraceback (most recent\n```")

    call_args = mock_client.chat.call_args
    _, kwargs = call_args
    model_role = kwargs.get("model_role") or call_args[0][1]
    assert model_role == "coder"


async def test_response_is_bot_response(
    orchestrator: Orchestrator,
) -> None:
    resp = await orchestrator.handle_text(1, None, "Привет")
    assert isinstance(resp, BotResponse)
    assert resp.text == "Mock LLM reply."
    assert resp.model_role in ("chat", "coder")


async def test_latency_ms_is_non_negative(
    orchestrator: Orchestrator,
) -> None:
    resp = await orchestrator.handle_text(1, None, "Привет")
    assert resp.latency_ms is not None
    assert resp.latency_ms >= 0
