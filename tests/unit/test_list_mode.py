"""Phase 5.5 Bug C — LIST-MODE rule in system prompt + detection."""

from __future__ import annotations

from datetime import date

import pytest

from kycai.agents.system_prompts import build_system_prompt, is_list_intent


@pytest.mark.parametrize(
    "q, expected",
    [
        # positive
        ("какие есть uncensored LLMs", True),
        ("перечисли топ-5 моделей", True),
        ("list of open source databases", True),
        ("top 10 crypto exchanges", True),
        ("примеры промптов для suno", True),
        ("назовите страны Европы", True),
        ("топ фильмов 2026 года", True),
        ("приведи список популярных фреймворков", True),
        # negative
        ("какой курс биткоина", False),
        ("что такое рекурсия", False),
        ("напиши функцию сортировки", False),
        ("погода в Казани", False),
    ],
)
def test_is_list_intent(q: str, expected: bool) -> None:
    assert is_list_intent(q) == expected


def test_list_mode_section_present_when_list_intent_true() -> None:
    p = build_system_prompt(
        "strong_yes",
        current_date=date(2026, 4, 20),
        list_intent=True,
    )
    assert "LIST-MODE RULE" in p
    assert "NEVER add 'similar examples' from your memory" in p
    assert "CRITICAL violation" in p


def test_list_mode_section_absent_when_no_intent() -> None:
    p = build_system_prompt(
        "strong_yes",
        current_date=date(2026, 4, 20),
        list_intent=False,
    )
    assert "LIST-MODE RULE" not in p


def test_list_mode_has_correct_example_and_wrong_example() -> None:
    """Prompt MUST show both ✓ correct and ✗ wrong patterns (few-shot)."""
    p = build_system_prompt("strong_yes", current_date=date(2026, 4, 20), list_intent=True)
    assert "✓ CORRECT" in p
    assert "✗ WRONG" in p
    # Anti-pattern explicitly names the XORTRON hallucination from production.
    assert "XORTRON" in p


def test_list_mode_orthogonal_to_weather() -> None:
    """Both flags on → both sections."""
    p = build_system_prompt(
        "strong_yes",
        current_date=date(2026, 4, 20),
        weather_intent=True,
        list_intent=True,
    )
    assert "WEATHER TOOL RULE" in p
    assert "LIST-MODE RULE" in p
