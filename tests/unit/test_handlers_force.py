"""Phase 5.4 — verify handlers auto-derive force_tool_use from heuristic."""

from __future__ import annotations

import pytest

from kycai.agents.router_heuristic import assess_search_need


@pytest.mark.parametrize(
    "query, expected_force",
    [
        ("курс доллара к рублю сегодня", True),  # strong_yes: fx_rate_ru
        ("Какая сейчас цена биткоина?", True),  # strong_yes: price_crypto_ru
        ("iPhone 2023 features", True),  # strong_yes: year_mismatch_2023
        ("recently released AI models", False),  # likely_yes — NOT forced
        ("кто сейчас мэр Москвы", False),  # likely_yes
        ("Что такое рекурсия?", False),  # likely_no
        ("Hello!", False),  # neutral
    ],
)
def test_force_derivation_from_signal(query: str, expected_force: bool):
    """Matches the rule used by text_handler + cmd_ask: strong_yes → force."""
    assess = assess_search_need(query)
    force = assess.signal == "strong_yes"
    assert force == expected_force, (
        f"query={query!r} signal={assess.signal} got force={force} expected={expected_force}"
    )
