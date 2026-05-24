"""Tests for litellm provider configuration."""

from __future__ import annotations

from kycai.llm.provider import CHAT_MODEL, CODER_MODEL, get_model_for_role


def test_chat_model_name():
    assert "Dolphin-Mistral" in CHAT_MODEL


def test_coder_model_name():
    assert "Qwen3-Coder" in CODER_MODEL


def test_get_model_for_chat():
    assert get_model_for_role("chat") == CHAT_MODEL


def test_get_model_for_coder():
    assert get_model_for_role("coder") == CODER_MODEL


def test_get_model_default_is_chat():
    assert get_model_for_role("unknown") == CHAT_MODEL
