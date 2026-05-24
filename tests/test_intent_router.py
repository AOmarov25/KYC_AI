"""Tests for keyword-based intent router."""

from __future__ import annotations

from kycai.agents.intent_router import classify_intent


def test_coding_intent():
    assert classify_intent("напиши python функцию для сортировки") == "coder"


def test_chat_intent():
    assert classify_intent("привет, как дела?") == "chat"


def test_empty_defaults_to_chat():
    assert classify_intent("") == "chat"


def test_debug_intent():
    assert classify_intent("fix this bug in my code") == "coder"
