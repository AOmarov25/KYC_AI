"""Chaos scenario 1 — LiteLLM proxy outage.

Verifies that when the upstream LLM proxy returns 500 / times out /
returns malformed JSON, handle_tooled_conversation catches the error and
returns a clean user-visible string — NOT a raw traceback and NOT empty.

Target: kycai.agents.agent_loop._GENERIC_LLM_FAILURE path at line ~490.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from kycai.agents import agent_loop as al
from kycai.agents.agent_loop import handle_tooled_conversation
from tests.fake_redis import FakeRedis

_USER = "tg:42"


# ── scripted-failure client helpers ──────────────────────────────────────────


def _patch_raising(monkeypatch, exc: Exception) -> None:
    """Patch _resolve_client so every completions.create call raises *exc*."""

    class _FailClient:
        class chat:
            class completions:
                @staticmethod
                async def create(**_kwargs):
                    raise exc

    monkeypatch.setattr(al, "_resolve_client", lambda _key=None: (_FailClient, False))


def _patch_malformed_response(monkeypatch, response_obj) -> None:
    """Patch _resolve_client to return an object that cannot be used as a normal response."""

    class _MalformedClient:
        class chat:
            class completions:
                @staticmethod
                async def create(**_kwargs):
                    return response_obj

    monkeypatch.setattr(al, "_resolve_client", lambda _key=None: (_MalformedClient, False))


@pytest.fixture
def redis() -> FakeRedis:
    return FakeRedis()


# ── tests ─────────────────────────────────────────────────────────────────────


async def test_llm_500_returns_clean_error_string(monkeypatch, redis):
    """HTTP 500 from the proxy raises a generic Exception.

    The loop must return the localised error string, not propagate the
    exception to the caller.
    """
    _patch_raising(monkeypatch, RuntimeError("500 Internal Server Error"))
    result = await handle_tooled_conversation(_USER, "hello", redis=redis)

    assert result, "result must not be empty"
    assert "Traceback" not in result, "raw traceback must never reach the user"
    assert "⚠" in result or "error" in result.lower() or "ошибка" in result.lower(), (
        "result should contain a user-visible error indicator"
    )


async def test_llm_timeout_returns_clean_error_string(monkeypatch, redis):
    """Network timeout (asyncio.TimeoutError) is treated like any other failure."""
    _patch_raising(monkeypatch, asyncio.TimeoutError("timed out after 300s"))
    result = await handle_tooled_conversation(_USER, "ping", redis=redis)

    assert result, "result must not be empty"
    assert "Traceback" not in result
    assert "⚠" in result or "ошибка" in result.lower() or "error" in result.lower()


async def test_llm_value_error_returns_clean_error_string(monkeypatch, redis):
    """Unexpected ValueError (e.g. JSON decode inside proxy client) must not crash."""
    _patch_raising(monkeypatch, ValueError("invalid literal for int()"))
    result = await handle_tooled_conversation(_USER, "calc", redis=redis)

    assert result, "result must not be empty"
    assert "Traceback" not in result


async def test_malformed_choices_list_empty_returns_generic_failure(monkeypatch, redis):
    """Non-streaming path: resp.choices is empty → falls back to _GENERIC_LLM_FAILURE.

    The production code at line ~472 handles AttributeError/IndexError and
    returns _GENERIC_LLM_FAILURE.
    """
    # Return a response object whose .choices is an empty list — triggers IndexError.
    empty_resp = SimpleNamespace(choices=[])
    _patch_malformed_response(monkeypatch, empty_resp)

    result = await handle_tooled_conversation(_USER, "what is 2+2", redis=redis)

    assert result, "result must not be empty"
    assert "Traceback" not in result
    assert al._GENERIC_LLM_FAILURE in result, (
        "malformed response should trigger the standard GENERIC_LLM_FAILURE message"
    )


async def test_malformed_choices_missing_attribute_returns_generic_failure(monkeypatch, redis):
    """Non-streaming path: resp.choices[0].message missing → AttributeError → _GENERIC_LLM_FAILURE."""
    # choices[0] has no .message attribute
    bad_choice = SimpleNamespace()  # no .message
    bad_resp = SimpleNamespace(choices=[bad_choice])
    _patch_malformed_response(monkeypatch, bad_resp)

    result = await handle_tooled_conversation(_USER, "test", redis=redis)

    assert result, "result must not be empty"
    assert "Traceback" not in result
    assert al._GENERIC_LLM_FAILURE in result


async def test_error_message_does_not_contain_internal_exception_text(monkeypatch, redis):
    """Internal exception details (stack frames, Python identifiers) must be scrubbed."""
    secret_detail = "internal_secret_key_12345"
    _patch_raising(monkeypatch, RuntimeError(f"Connection failed: {secret_detail}"))

    result = await handle_tooled_conversation(_USER, "anything", redis=redis)

    # The raw exception message should NOT leak into the user-visible output.
    assert secret_detail not in result, (
        "raw exception text must not appear in user-visible error"
    )
