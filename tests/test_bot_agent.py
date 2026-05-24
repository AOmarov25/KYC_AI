"""Tests for litellm-based bot agent."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kycai.agents.bot_agent import run_agent


@pytest.fixture()
def _mock_litellm():
    """Patch litellm.acompletion to return a fake response."""
    choice = MagicMock()
    choice.message.content = "Hello!"
    resp = MagicMock()
    resp.choices = [choice]

    with patch(
        "kycai.agents.bot_agent.litellm.acompletion",
        new=AsyncMock(return_value=resp),
    ) as m:
        yield m


@pytest.mark.usefixtures("_mock_litellm")
async def test_run_agent_returns_dict():
    result = await run_agent(tid=111, text="привет", role="chat")
    assert isinstance(result, dict)
    assert result["text"] == "Hello!"
    assert result["role"] == "chat"
    assert "latency_ms" in result
    assert "model" in result


@pytest.mark.usefixtures("_mock_litellm")
async def test_run_agent_coder_role():
    result = await run_agent(tid=222, text="write code", role="coder")
    assert result["role"] == "coder"


@pytest.mark.usefixtures("_mock_litellm")
async def test_run_agent_with_history():
    history = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}]
    result = await run_agent(tid=333, text="next", role="chat", history=history)
    assert result["text"] == "Hello!"


@pytest.mark.usefixtures("_mock_litellm")
async def test_run_agent_with_system_extra():
    result = await run_agent(tid=444, text="test", role="chat", system_extra="Be brief.")
    assert result["text"] == "Hello!"
