"""Verify that 3-tier complexity routing actually selects the correct model."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from kycai.agents.bot_agent import run_agent, stream_agent
from kycai.llm.provider import CHAT_MODEL

_PATCH_LITELLM = "kycai.agents.bot_agent.litellm.acompletion"


def _mock_response(text: str = "Hello"):
    resp = AsyncMock()
    resp.choices = [AsyncMock()]
    resp.choices[0].message.content = text
    return resp


@pytest.mark.asyncio
async def test_run_agent_uses_explicit_model():
    with patch(_PATCH_LITELLM, new_callable=AsyncMock, return_value=_mock_response()) as mock:
        result = await run_agent(tid=1, text="hello", role="chat", model="kus-ai-70b")
        mock.assert_called_once()
        assert mock.call_args.kwargs["model"] == "kus-ai-70b"
        assert result["model"] == "kus-ai-70b"


@pytest.mark.asyncio
async def test_run_agent_falls_back_to_role_model():
    with patch(_PATCH_LITELLM, new_callable=AsyncMock, return_value=_mock_response()) as mock:
        result = await run_agent(tid=1, text="hello", role="chat")
        mock.assert_called_once()
        assert mock.call_args.kwargs["model"] == CHAT_MODEL
        assert result["model"] == CHAT_MODEL


@pytest.mark.asyncio
async def test_stream_agent_uses_explicit_model():
    chunk = AsyncMock()
    chunk.choices = [AsyncMock()]
    chunk.choices[0].delta.content = "Hi"

    async def fake_stream(*a, **kw):
        yield chunk

    with patch(_PATCH_LITELLM, new_callable=AsyncMock) as mock:
        mock.return_value = fake_stream()
        chunks = []
        async for c in stream_agent(tid=1, text="hello", role="chat", model="kus-ai-8b"):
            chunks.append(c)
        assert mock.call_args.kwargs["model"] == "kus-ai-8b"
