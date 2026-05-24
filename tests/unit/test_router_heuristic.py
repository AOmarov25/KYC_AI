"""Unit tests for kycai.agents.router_heuristic — 35-case matrix.

Uses a fixed ``now=datetime(2026, 4, 20)`` so the dynamic year-mismatch
check is deterministic: years < 2025 trip strong_yes, 2025/2026 do not.
"""

from __future__ import annotations

from datetime import datetime

import pytest

from kycai.agents.router_heuristic import (
    QUERY_LENGTH_CAP,
    AssessResult,
    assess_search_need,
)

_NOW = datetime(2026, 4, 20)


# ── strong_yes (15) ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "query, expected_reason",
    [
        ("What is the current price of bitcoin?", "price_crypto_en"),
        ("btc price today", "price_crypto_en"),
        ("Какая сейчас цена биткоина?", "price_crypto_ru"),
        ("курс доллара к рублю на сегодня", "fx_rate_ru"),
        ("курс юаня к рублю", "fx_rate_ru"),
        ("какая ставка ЦБ РФ сейчас", "cb_rate_ru"),
        ("weather in Moscow tomorrow", "weather_en"),
        ("погода в Москве сегодня", "weather_ru"),
        ("latest news on Anthropic", "news_en"),
        ("что произошло сегодня в мире", "happened_ru"),
        ("вышел ли iOS 18 уже", "released_ru"),
        ("сколько стоит iPhone 17", "price_general_ru"),
        ("сколько сейчас стоит доллар", "price_general_ru"),
        ("iPhone 2024 features", "year_mismatch_2024"),
        ("какая ситуация была в 2020 году", "year_mismatch_2020"),
    ],
)
def test_strong_yes(query: str, expected_reason: str) -> None:
    r = assess_search_need(query, now=_NOW)
    assert r.signal == "strong_yes", f"{query!r} → {r}"
    assert r.reason == expected_reason, f"{query!r} reason={r.reason}"


# ── likely_yes (9) ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "query, expected_reason",
    [
        ("who is the CEO of OpenAI right now", "who_is_now_en"),
        ("recently released AI models", "recent_en"),
        ("currently popular JS frameworks", "now_en"),
        ("кто сейчас президент Франции", "who_is_now_ru"),
        ("в Москве сейчас холодно", "geo_temporal_ru"),
        ("буквально вчера вышла статья", "recent_ru"),
        ("на завтра прогноз", "now_ru"),
        ("кто сейчас мэр Москвы", "who_is_now_ru"),
        ("кто нынешний президент Казахстана", "who_is_now_ru"),
    ],
)
def test_likely_yes(query: str, expected_reason: str) -> None:
    r = assess_search_need(query, now=_NOW)
    assert r.signal == "likely_yes", f"{query!r} → {r}"
    assert r.reason == expected_reason, f"{query!r} reason={r.reason}"


# ── likely_no (7) — FP traps + override-wins-over-year-mismatch ──────────────


@pytest.mark.parametrize(
    "query, expected_reason",
    [
        # FP traps
        ("что такое курс валют в экономике", "concept_ru"),
        ("объясни понятие текущий счёт", "concept_ru"),
        ("напиши функцию для парсинга новостей", "coding_task"),
        ("история последних разработок AI", "history_ru"),
        # Override-wins: history beats year_mismatch
        ("что было в истории 2020 года", "history_ru"),
        # Explanatory patterns
        ("how does TCP handshake work", "how_does_en"),
        ("write a Python hello world", "coding_task"),
    ],
)
def test_likely_no(query: str, expected_reason: str) -> None:
    r = assess_search_need(query, now=_NOW)
    assert r.signal == "likely_no", f"{query!r} → {r}"
    assert r.reason == expected_reason, f"{query!r} reason={r.reason}"


# ── neutral (4) ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "query",
    [
        "hello",
        "explain monads in Haskell",
        "describe the binary search algorithm",
        "напиши короткое стихотворение",
    ],
)
def test_neutral(query: str) -> None:
    r = assess_search_need(query, now=_NOW)
    assert r.signal == "neutral", f"{query!r} → {r}"
    assert r.reason == "no_match"
    assert r.matched == ""


# ── edge / structural tests ──────────────────────────────────────────────────


def test_return_type_is_namedtuple():
    r = assess_search_need("hello", now=_NOW)
    assert isinstance(r, AssessResult)
    # Unpackable
    signal, reason, matched = r
    assert signal == "neutral"
    assert reason == "no_match"
    assert matched == ""


def test_length_cap_truncates_input():
    # Prepend benign text, follow with harmful-looking pattern past the cap.
    # If truncation works, the tail is never scanned → neutral.
    long_input = ("a " * (QUERY_LENGTH_CAP // 2)) + " btc price"
    assert len(long_input) > QUERY_LENGTH_CAP
    r = assess_search_need(long_input, now=_NOW)
    # "btc price" lives past the cap; truncated query yields no match.
    assert r.signal == "neutral"


def test_year_mismatch_ignores_current_and_previous_year():
    # 2025 and 2026 must NOT trip the mismatch check (< current_year-1 = 2025).
    r2025 = assess_search_need("iPhone 2025 review", now=_NOW)
    r2026 = assess_search_need("iPhone 2026 review", now=_NOW)
    assert r2025.signal == "neutral", r2025
    assert r2026.signal == "neutral", r2026


def test_year_mismatch_first_older_year_wins():
    r = assess_search_need("comparing 2022 and 2018 trends", now=_NOW)
    assert r.signal == "strong_yes"
    # First-encountered older year is reported.
    assert r.reason == "year_mismatch_2022"
    assert r.matched == "2022"


def test_likely_no_wins_over_year_mismatch():
    # "история 2020" — история is likely_no, should win over year_mismatch.
    r = assess_search_need("история Олимпиады 2020 года", now=_NOW)
    assert r.signal == "likely_no"
    assert r.reason == "history_ru"


def test_coding_task_split_regex_no_backtracking():
    # Non-trivial benign prefix (well within QUERY_LENGTH_CAP) then the
    # verb+noun trigger. Original \bVERB\b.*\bNOUN\b would backtrack on
    # this shape; the split two-regex implementation is linear.
    payload = ("word " * 300) + "напиши функцию"  # ~1500 chars, under cap
    assert len(payload) < QUERY_LENGTH_CAP
    r = assess_search_need(payload, now=_NOW)
    assert r.signal == "likely_no"
    assert r.reason == "coding_task"


def test_matched_preserves_original_case():
    r = assess_search_need("Latest News about AI", now=_NOW)
    assert r.signal == "strong_yes"
    assert r.reason == "news_en"
    # Case-insensitive match but matched substring keeps original casing.
    assert r.matched == "Latest News"


def test_default_now_uses_datetime_now():
    # No `now` arg — should not raise, and year_mismatch still works for
    # a clearly-old year regardless of when the test runs.
    r = assess_search_need("iPhone 2015 features")
    assert r.signal == "strong_yes"
    assert r.reason.startswith("year_mismatch_")


# ── Phase E.22 — recency triggers (FDA-fabrication regression) ────────────


@pytest.mark.parametrize(
    "query, expected_reason",
    [
        # The exact wording that produced the FDA hallucination on
        # 2026-04-26 05:33 UTC. Pre-E.22 the heuristic returned
        # ``likely_no`` / ``neutral`` so the agent loop did not force
        # web_search and the model fabricated 21 CFR citations.
        (
            "Какие изменения в FDA Clinical Trial Reporting Requirements "
            "после March 2026? Specific citation numbers и effective dates.",
            "recency_after_year_ru",
        ),
        # Pure Russian month + year
        ("после марта 2026 что нового", "recency_after_year_ru"),
        # Mixed-language: Russian "после" + English month
        ("после March 2026 что нового", "recency_after_year_ru"),
        # English "after <year>"
        ("after 2025 what new GDPR rules apply", "recency_after_year_en"),
        # English "after <month> <year>"
        (
            "after January 2026 are there new SEC reporting requirements",
            "recency_after_year_en",
        ),
        ("since June 2025 new AML guidance", "recency_after_year_en"),
        # Regulatory update without year cue
        (
            "FDA new rules amendments 2026 что изменилось",
            "regulatory_update",
        ),
        ("recent changes to GDPR amendments", "regulatory_update"),
        ("новые регламенты ISO 27001 обновления", "regulatory_update"),
    ],
)
def test_strong_yes_recency_triggers(query: str, expected_reason: str) -> None:
    r = assess_search_need(query, now=_NOW)
    assert r.signal == "strong_yes", (
        f"expected strong_yes for {query!r}, got {r.signal} ({r.reason})"
    )
    assert r.reason == expected_reason


def test_recency_does_not_misfire_on_history() -> None:
    """``history`` likely_no pattern should still beat the recency
    trigger because history queries don't need fresh web data."""
    r = assess_search_need("история развития интернета после 2010 года", now=_NOW)
    # likely_no_patterns scan first → wins.
    assert r.signal == "likely_no"
    assert r.reason.startswith("history")


def test_recency_does_not_misfire_on_concept_questions() -> None:
    r = assess_search_need(
        "что такое квантовая суперпозиция и как она работает",
        now=_NOW,
    )
    assert r.signal == "likely_no"
