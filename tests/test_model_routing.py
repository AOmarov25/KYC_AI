"""Tests for current model routing (8B/24B)."""

from __future__ import annotations

from kycai.agents.intent_router import classify_complexity


def test_simple_query_routes_to_8b() -> None:
    assert classify_complexity("привет как дела") == "8b"


def test_medium_query_routes_to_24b() -> None:
    assert classify_complexity("объясни теорию относительности простыми словами") == "24b"


def test_complex_query_routes_to_24b() -> None:
    assert classify_complexity("напиши функцию сортировки на python с тестами") == "24b"


def test_empty_defaults_to_8b() -> None:
    assert classify_complexity("") == "8b"


def test_code_keyword_routes_to_24b() -> None:
    assert classify_complexity("debug this function please") == "24b"


def test_analysis_routes_to_24b() -> None:
    assert classify_complexity("проанализируй этот текст и найди основные идеи") == "24b"
