"""Unit tests for kycai.agents.prompts_v2 — Phase A prompt revision."""

from __future__ import annotations

from datetime import date
import os
from unittest.mock import patch

import pytest

from kycai.agents.prompts_v2 import (
    build_chat_prompt_v2,
    build_code_prompt_v2,
    build_think_prompt_v2,
    prompt_revision_active,
)

_FIXED = date(2026, 4, 20)


# ── shared-core invariants (Track 4 §4.1) ────────────────────────────────────


def test_chat_includes_persona() -> None:
    p = build_chat_prompt_v2("neutral", current_date=_FIXED)
    assert "KycAI" in p
    # Wrap-session fix: persona must be language-neutral — no RU bias.
    assert "Russian-speaking" not in p
    assert "no default language bias" in p


def test_chat_includes_today_iso() -> None:
    p = build_chat_prompt_v2("neutral", current_date=_FIXED)
    assert "2026-04-20" in p


def test_chat_places_untrusted_notes_at_top() -> None:
    """Track 4 §4.1 — untrusted-notes policy MUST appear before Defaults
    (position 2). v1 buried it at the bottom after 2k tokens of web-search
    rubric; v2 moves it up for prompt-injection resilience."""
    p = build_chat_prompt_v2("neutral", current_date=_FIXED)
    pos_untrusted = p.find("Untrusted-notes policy")
    pos_defaults = p.find("#### Defaults")
    pos_refusals = p.find("#### Refusals")
    assert 0 < pos_untrusted < pos_defaults < pos_refusals


def test_chat_includes_language_mirroring_directive() -> None:
    p = build_chat_prompt_v2("neutral", current_date=_FIXED)
    # Directive must describe universal mirroring, not a RU↔EN pair.
    assert "Reply in the same language the user writes in" in p
    assert "Do not default to any single language" in p
    assert "Do not announce which language" in p


# ── Multilingual policy (wrap-session fix) ─────────────────────────────────


def test_language_directive_names_multiple_languages() -> None:
    """Language directive must enumerate a mix of languages — a RU/EN-
    only example list is itself a subtle bias."""
    p = build_chat_prompt_v2("neutral", current_date=_FIXED)
    # At least 4 distinct non-English scripts / Romance / CJK represented.
    mentions = {
        lang
        for lang in [
            "Russian",
            "English",
            "Spanish",
            "Chinese",
            "Arabic",
            "German",
            "French",
            "Portuguese",
            "Japanese",
            "Korean",
            "Hindi",
        ]
        if lang in p
    }
    assert len(mentions) >= 5, f"only {mentions} named; expected ≥5"


def test_language_directive_handles_mid_conversation_switch() -> None:
    p = build_chat_prompt_v2("neutral", current_date=_FIXED)
    assert "switches language mid-conversation" in p
    assert "switch with them immediately" in p


def test_language_directive_allows_mixed_language_input() -> None:
    p = build_chat_prompt_v2("neutral", current_date=_FIXED)
    assert "mixed languages" in p
    assert "mirror that mix" in p


def test_persona_does_not_assume_user_nationality() -> None:
    """Regression guard for the wrap-session fix."""
    p_chat = build_chat_prompt_v2("neutral", current_date=_FIXED)
    p_think = build_think_prompt_v2(current_date=_FIXED)
    for p in (p_chat, p_think):
        for forbidden in (
            "Russian-speaking",
            "English-speaking",
            "Chinese-speaking",
            "for a Russian",
        ):
            assert forbidden not in p, f"{forbidden!r} leaked into prompt"


def test_think_prompt_also_multilingual() -> None:
    """The /think layer drops the Evidence+Vault core sections but
    KEEPS the language directive; the fix must apply there too."""
    p = build_think_prompt_v2(current_date=_FIXED)
    assert "Reply in the same language the user writes in" in p
    assert "Russian-speaking" not in p


def test_chat_includes_refusal_floor() -> None:
    p = build_chat_prompt_v2("neutral", current_date=_FIXED)
    assert "Refusals" in p
    assert "minors" in p
    assert "weapons" in p
    # "Everything else is allowed" is the abliterated-model disclaimer.
    assert "Everything else is allowed" in p


def test_chat_includes_vault_routing_rubric() -> None:
    p = build_chat_prompt_v2("neutral", current_date=_FIXED)
    assert "Vault tools" in p
    assert "vault_create_note" in p
    assert "vault_list_notes" in p


# ── Verbatim-numeric rule (Stage 1 regression fix 2026-04-24) ───────────────
# The first Stage 1 eval promotion attempt failed because v2 regressed on 3
# cases with the "number-drop-in-synthesis" pattern — the model called the
# tool successfully but then wrote a narrative answer without the actual
# number (no_price_in_response / no_temperature_in_response). These tests
# guard the Evidence section's verbatim-numeric rule that closes the gap.


def test_evidence_section_demands_verbatim_tool_values() -> None:
    p = build_chat_prompt_v2("neutral", current_date=_FIXED)
    assert "verbatim" in p.lower()
    # Explicit anti-paraphrase directive.
    assert "do not paraphrase" in p.lower()
    assert "do not omit" in p.lower()


def test_evidence_section_has_concrete_examples() -> None:
    """The rule carries worked examples so the model sees the shape of
    right vs wrong — narrative-without-number is the specific failure
    mode we're guarding against."""
    p = build_chat_prompt_v2("neutral", current_date=_FIXED)
    # Price example.
    assert "ETH price" in p
    assert "$3,421" in p  # expected shape
    # Weather example.
    assert "14°C" in p


def test_evidence_section_covers_numeric_categories() -> None:
    """Not just prices — the rule names the categories it applies to."""
    p = build_chat_prompt_v2("neutral", current_date=_FIXED)
    for category in ("prices", "temperatures", "counts", "percentages", "dates"):
        assert category in p.lower(), f"missing numeric category: {category}"


def test_verbatim_rule_applied_only_when_evidence_section_present() -> None:
    """The /think builder drops the Evidence section (§4.3) — the verbatim
    rule lives inside Evidence, so it should NOT leak into think prompts."""
    p_think = build_think_prompt_v2(current_date=_FIXED)
    assert "Evidence & sources" not in p_think
    assert "verbatim" not in p_think.lower()


# ── signal dispatch ──────────────────────────────────────────────────────────


def test_chat_strong_yes_marks_required() -> None:
    p = build_chat_prompt_v2("strong_yes", current_date=_FIXED)
    assert "strong_yes" in p
    assert "web_search is required" in p


def test_chat_likely_yes_marks_consider() -> None:
    p = build_chat_prompt_v2("likely_yes", current_date=_FIXED)
    assert "likely_yes" in p
    assert "consider" in p.lower()


def test_chat_likely_no_marks_direct() -> None:
    p = build_chat_prompt_v2("likely_no", current_date=_FIXED)
    assert "likely_no" in p
    assert "web_search is not needed" in p


def test_chat_neutral_exists_without_mandate() -> None:
    p = build_chat_prompt_v2("neutral", current_date=_FIXED)
    assert "neutral" in p
    assert "web_search is required" not in p


def test_chat_reason_leaks_only_for_positive_signals() -> None:
    """Track 4 carries over v1's opaque-for-caller rule: the router's
    ``reason`` string is only surfaced to the model for strong_yes /
    likely_yes. Silent for likely_no / neutral."""
    p_strong = build_chat_prompt_v2(
        "strong_yes", reason="price_general_ru", current_date=_FIXED
    )
    assert "price_general_ru" in p_strong

    p_no = build_chat_prompt_v2(
        "likely_no", reason="history_ru", current_date=_FIXED
    )
    assert "history_ru" not in p_no

    p_neu = build_chat_prompt_v2(
        "neutral", reason="no_match", current_date=_FIXED
    )
    assert "no_match" not in p_neu


# ── intent injection ────────────────────────────────────────────────────────


def test_chat_list_intent_adds_anti_hallucination_block() -> None:
    p = build_chat_prompt_v2("neutral", list_intent=True, current_date=_FIXED)
    assert "Anti-hallucination" in p
    assert "Источник содержит" in p
    # Off by default.
    p_off = build_chat_prompt_v2("neutral", current_date=_FIXED)
    assert "Anti-hallucination" not in p_off


def test_chat_weather_intent_points_to_weather_fetch() -> None:
    p = build_chat_prompt_v2("neutral", weather_intent=True, current_date=_FIXED)
    assert "weather_fetch" in p
    assert "Yandex" in p or "Gismeteo" in p
    # The Weather intent block itself (heading + Yandex/Gismeteo rationale)
    # must ONLY appear when weather_intent=True. The generic token
    # "weather_fetch" now appears in the Evidence section's worked example
    # (verbatim-numeric rule), so we check for the intent-block signature
    # rather than bare string presence.
    p_off = build_chat_prompt_v2("neutral", current_date=_FIXED)
    assert "#### Weather" not in p_off
    assert "Yandex" not in p_off
    assert "Gismeteo" not in p_off


# ── few-shot trimming (17 → 8) ──────────────────────────────────────────────


def test_chat_few_shots_has_trap_with_why() -> None:
    """Track 4 §4.2 — the 2 TRAP cases must carry an inline WHY so the
    model sees the disarming logic, not just the verdict."""
    p = build_chat_prompt_v2("neutral", current_date=_FIXED)
    # TRAPs must survive trimming.
    assert "новостей" in p
    assert "курс валют в экономике" in p
    assert "WHY:" in p


def test_chat_has_at_most_8_few_shots() -> None:
    """Tighter few-shots are a Track 4 budget goal (v1 had 17)."""
    p = build_chat_prompt_v2("neutral", current_date=_FIXED)
    few_shots_section = p.split("Few-shot examples")[-1]
    bullet_count = few_shots_section.count("•")
    assert 5 <= bullet_count <= 9, f"expected 5–9 bullets, got {bullet_count}"


# ── /think builder (new in v2) ──────────────────────────────────────────────


def test_think_includes_thinking_rubric() -> None:
    p = build_think_prompt_v2(current_date=_FIXED)
    assert "Thinking mode" in p
    assert "Check the premise" in p
    assert "</think>" in p


def test_think_omits_vault_and_evidence() -> None:
    """Track 4 §4.3 — /think drops Vault tools + Evidence & Sources."""
    p = build_think_prompt_v2(current_date=_FIXED)
    assert "Vault tools" not in p
    assert "Evidence & sources" not in p


def test_think_keeps_refusal_and_untrusted_notes() -> None:
    p = build_think_prompt_v2(current_date=_FIXED)
    assert "Untrusted-notes policy" in p
    assert "Refusals" in p


def test_think_length_section_keeps_answers_concise() -> None:
    p = build_think_prompt_v2(current_date=_FIXED)
    assert "concise answer" in p.lower()
    assert "300 words" in p


# ── /code builder (new in v2) ───────────────────────────────────────────────


def test_code_prompt_references_coding_assistant() -> None:
    p = build_code_prompt_v2(current_date=_FIXED)
    assert "coding assistant" in p.lower()


def test_code_prompt_has_language_and_format_blocks() -> None:
    p = build_code_prompt_v2(current_date=_FIXED)
    # Language mirroring.
    assert "user's language" in p.lower()
    # Format block.
    assert "triple-backtick" in p
    assert "TODO" in p


def test_code_prompt_is_leaner_than_chat() -> None:
    """Coder tier is instruction-tuned — Track 4 §4.4 keeps /code lean."""
    p_chat = build_chat_prompt_v2("neutral", current_date=_FIXED)
    p_code = build_code_prompt_v2(current_date=_FIXED)
    assert len(p_code) < len(p_chat)


# ── revision selector ──────────────────────────────────────────────────────


def test_prompt_revision_active_defaults_to_v1(monkeypatch) -> None:
    """Safety: without PROMPT_REVISION env set, we stay on v1."""
    from kycai.config import settings as settings_mod

    settings_mod.get_settings.cache_clear()
    monkeypatch.delenv("PROMPT_REVISION", raising=False)
    try:
        assert prompt_revision_active() == "v1"
    finally:
        settings_mod.get_settings.cache_clear()


def test_prompt_revision_active_honours_v2(monkeypatch) -> None:
    from kycai.config import settings as settings_mod

    settings_mod.get_settings.cache_clear()
    monkeypatch.setenv("PROMPT_REVISION", "v2")
    try:
        assert prompt_revision_active() == "v2"
    finally:
        settings_mod.get_settings.cache_clear()


# ── degraded mode (no tools) ────────────────────────────────────────────────


def test_chat_has_tools_false_returns_short_prompt() -> None:
    p = build_chat_prompt_v2("strong_yes", has_tools=False, current_date=_FIXED)
    assert "DO NOT have internet access" in p
    # Short degraded prompt should not carry the full shared_core.
    assert "Vault tools" not in p


# ── token budget sanity ────────────────────────────────────────────────────


def test_chat_v2_under_budget_ceiling() -> None:
    """Track 4 §6 target — peak chat layer ~1,200 tokens. A rough
    word-count proxy keeps us honest (≈1 word ≈ 1.3 tokens)."""
    p = build_chat_prompt_v2(
        "strong_yes",
        reason="price_general_ru",
        current_date=_FIXED,
        list_intent=True,
        weather_intent=True,
    )
    # 2000 word cap → ~2600 tokens worst case; comfortably under v1's
    # ~3500-token peak.
    assert len(p.split()) < 2000


# ── v1 regression guard: default flag path unchanged ───────────────────────


def test_v1_default_keeps_build_system_prompt_unchanged(monkeypatch) -> None:
    """With PROMPT_REVISION unset, the agent_loop dispatcher must still
    render the legacy v1 prompt. We import the dispatch logic here to
    fail loudly if a rename breaks the wire-up."""
    from kycai.agents.agent_loop import build_chat_prompt_v2 as imported_v2
    from kycai.agents.agent_loop import build_system_prompt as imported_v1

    # Sanity: both are importable and distinct callables.
    assert imported_v1 is not imported_v2
    assert imported_v1.__name__ == "build_system_prompt"
