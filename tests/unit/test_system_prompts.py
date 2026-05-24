"""Unit tests for kycai.agents.system_prompts — signal-dispatched prompts."""

from __future__ import annotations

from datetime import date

import pytest

from kycai.agents.router_heuristic import SearchSignal
from kycai.agents.system_prompts import (
    _FEW_SHOTS,
    build_system_prompt,
)

_FIXED = date(2026, 4, 20)


# ── variant directives ───────────────────────────────────────────────────────


def test_strong_yes_contains_MUST() -> None:
    p = build_system_prompt("strong_yes", current_date=_FIXED)
    assert "MUST call web_search" in p


def test_likely_yes_contains_consider() -> None:
    p = build_system_prompt("likely_yes", current_date=_FIXED)
    assert "Consider calling web_search" in p


def test_likely_no_contains_NOT_needed() -> None:
    p = build_system_prompt("likely_no", current_date=_FIXED)
    assert "NOT needed" in p


def test_neutral_has_no_variant_directive() -> None:
    p = build_system_prompt("neutral", current_date=_FIXED)
    # Variant-specific directives (strong_yes / strong_no) must not leak
    # into neutral signal. Honesty/cloud "MUST" lines are common to all
    # variants and intentionally retained.
    assert "MUST call web_search" not in p
    assert "search is NOT needed" not in p
    assert "web_search only if you need" in p


# ── has_tools=False degraded mode ────────────────────────────────────────────


def test_has_tools_false_has_no_citation_section() -> None:
    p = build_system_prompt("strong_yes", has_tools=False, current_date=_FIXED)
    assert "Sources:" not in p
    assert "CITATION REQUIREMENT" not in p


def test_has_tools_false_mentions_no_internet() -> None:
    p = build_system_prompt("strong_yes", has_tools=False, current_date=_FIXED)
    assert "DO NOT have internet access" in p
    assert "Never fabricate citations" in p


# ── current_date injection ───────────────────────────────────────────────────


def test_current_date_injected_into_output() -> None:
    p = build_system_prompt("neutral", current_date=_FIXED)
    assert "2026-04-20" in p


def test_current_date_defaults_to_today() -> None:
    from datetime import UTC, datetime

    today = datetime.now(UTC).date().isoformat()
    p = build_system_prompt("neutral")
    assert today in p


# ── few-shot presence ────────────────────────────────────────────────────────


@pytest.mark.parametrize("signal", ["strong_yes", "likely_yes", "likely_no", "neutral"])
def test_all_17_few_shots_present_when_has_tools(signal: SearchSignal) -> None:
    p = build_system_prompt(signal, current_date=_FIXED)
    # Each query substring must appear verbatim in the rendered prompt.
    for query, _action in _FEW_SHOTS:
        assert query in p, f"few-shot {query!r} missing for signal={signal}"


# ── reason-hint visibility ───────────────────────────────────────────────────


def test_reason_in_strong_yes_prompt() -> None:
    p = build_system_prompt("strong_yes", reason="price_general_ru", current_date=_FIXED)
    assert "'price_general_ru'" in p
    assert "Search strongly recommended" in p


def test_reason_in_likely_yes_prompt() -> None:
    p = build_system_prompt("likely_yes", reason="recent_ru", current_date=_FIXED)
    assert "'recent_ru'" in p
    assert "probably helpful" in p


def test_reason_NOT_in_likely_no_prompt() -> None:
    # Defense-in-depth: even if caller passes reason, likely_no must drop it.
    p = build_system_prompt("likely_no", reason="history_ru", current_date=_FIXED)
    assert "history_ru" not in p
    assert "Routing hint" not in p


def test_reason_NOT_in_neutral_prompt() -> None:
    p = build_system_prompt("neutral", reason="no_match", current_date=_FIXED)
    assert "no_match" not in p
    assert "Routing hint" not in p


# ── citation requirement ─────────────────────────────────────────────────────


@pytest.mark.parametrize("signal", ["strong_yes", "likely_yes", "likely_no", "neutral"])
def test_citation_requirement_present_in_all_has_tools_true_variants(
    signal: SearchSignal,
) -> None:
    p = build_system_prompt(signal, current_date=_FIXED)
    assert "Sources:" in p
    assert "CITATION REQUIREMENT" in p


# ── year threshold rolling (must-fix) ────────────────────────────────────────


def test_year_threshold_rendered_dynamically_2026() -> None:
    p = build_system_prompt("strong_yes", current_date=date(2026, 4, 20))
    assert "Year 2026 — current" in p
    assert "Year 2025 — recent" in p
    # Stale years: 2024, 2023, 2022, 2021
    assert "2024, 2023, 2022, 2021" in p


def test_year_threshold_rendered_dynamically_2027() -> None:
    p = build_system_prompt("strong_yes", current_date=date(2027, 4, 20))
    assert "Year 2027 — current" in p
    assert "Year 2026 — recent" in p
    assert "2025, 2024, 2023, 2022" in p
    # 2026 (current-1) must NOT be in the stale list
    assert "2025, 2024, 2023, 2022, 2026" not in p


# ── Phase 5.4: two-step search→fetch pattern ────────────────────────────────


def test_strong_yes_prompt_has_two_step_section() -> None:
    p = build_system_prompt("strong_yes", current_date=_FIXED)
    assert "TWO-STEP SEARCH→FETCH" in p
    assert "ALWAYS call web_fetch" in p
    assert "Snippet-only answers are FORBIDDEN" in p


def test_likely_yes_prompt_has_two_step_section() -> None:
    p = build_system_prompt("likely_yes", current_date=_FIXED)
    assert "TWO-STEP SEARCH→FETCH" in p
    assert "ALWAYS call web_fetch" in p


def test_likely_no_prompt_has_no_two_step_section() -> None:
    p = build_system_prompt("likely_no", current_date=_FIXED)
    assert "TWO-STEP SEARCH→FETCH" not in p
    assert "ALWAYS call web_fetch" not in p


def test_neutral_prompt_has_no_two_step_section() -> None:
    p = build_system_prompt("neutral", current_date=_FIXED)
    assert "TWO-STEP SEARCH→FETCH" not in p


def test_two_step_section_contains_bitcoin_fewshot() -> None:
    """The first few-shot teaches the search→fetch→quote flow for prices."""
    p = build_system_prompt("strong_yes", current_date=_FIXED)
    assert "Какой курс биткоина?" in p
    assert "web_fetch(coinmarketcap_url)" in p
