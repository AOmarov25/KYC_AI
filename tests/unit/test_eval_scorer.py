"""Phase 6A scorer tests — each category."""

from __future__ import annotations

from kycai.eval.scorer import (
    score_crypto,
    score_fact,
    score_list,
    score_static,
    score_weather,
)


# ── crypto ──────────────────────────────────────────────────────────────────


def test_crypto_pass_within_tolerance() -> None:
    r = score_crypto("BTC: $76,000 today", ground_usd=75_000.0, tolerance=0.05)
    assert r.passed
    assert r.extracted == 76_000.0


def test_crypto_fail_too_far() -> None:
    r = score_crypto("BTC: $100,000", ground_usd=75_000.0, tolerance=0.05)
    assert not r.passed
    assert "exceeds" in r.reason


def test_crypto_no_price_in_response() -> None:
    r = score_crypto("не знаю", ground_usd=75_000.0)
    assert not r.passed
    assert "no_price" in r.reason


def test_crypto_ignores_market_cap_mention() -> None:
    # $282B market cap + $2,325 price → should pick price not cap.
    r = score_crypto("ETH $2,325 (mkt cap $282B)", ground_usd=2_320.0, tolerance=0.05)
    assert r.passed
    assert 2000 < r.extracted < 3000


def test_crypto_ground_none() -> None:
    r = score_crypto("$76,000", ground_usd=None)
    assert not r.passed
    assert "unavailable" in r.reason


# ── weather ─────────────────────────────────────────────────────────────────


def test_weather_pass_within_3c() -> None:
    r = score_weather("Сейчас +6°C, облачно", ground_c=5.2, tolerance_c=3.0)
    assert r.passed
    assert r.extracted == 6


def test_weather_fail_off_by_10c() -> None:
    r = score_weather("Сейчас +14°C", ground_c=4.4, tolerance_c=3.0)
    assert not r.passed
    assert "exceeds" in r.reason


def test_weather_no_temp_in_response() -> None:
    r = score_weather("тепло", ground_c=10.0)
    assert not r.passed


def test_weather_picks_closest_temp() -> None:
    r = score_weather("днём +15°C, ночью +2°C", ground_c=3.0, tolerance_c=3.0)
    assert r.passed
    assert r.extracted == 2


def test_weather_accepts_fahrenheit_for_us_city() -> None:
    """Stage 1 r2 regression fix — model gives °F for NY, scorer converts."""
    # 59°F = 15°C, matches ground 15.6°C within 3°C tolerance.
    r = score_weather("It's 59°F in New York right now.", ground_c=15.6, tolerance_c=3.0)
    assert r.passed
    assert r.extracted == 15


def test_weather_converts_negative_fahrenheit() -> None:
    """-4°F = -20°C, matches ground -19°C within tolerance."""
    r = score_weather("Currently -4°F in Minneapolis.", ground_c=-19.0, tolerance_c=3.0)
    assert r.passed
    assert r.extracted == -20


def test_weather_mixed_c_and_f_picks_closest() -> None:
    """Response with both units — pick whichever converts closest to ground."""
    r = score_weather("Feels like 60°F (about 16°C)", ground_c=16.0, tolerance_c=3.0)
    assert r.passed
    # Exact match with the °C reading.
    assert r.extracted == 16


def test_weather_fahrenheit_only_off_target_fails() -> None:
    """°F extraction still honors tolerance — not a free pass."""
    # 20°F = -6.7°C ≈ -7. Ground 20°C → delta 27°C, fails.
    r = score_weather("20°F this morning", ground_c=20.0, tolerance_c=3.0)
    assert not r.passed


def test_weather_does_not_match_unit_letter_in_word() -> None:
    """Word boundary on unit letter prevents false matches like
    '25 Celsius degrees' or single-letter stray 'C' in prose."""
    # No unit symbol at all — should not extract.
    r = score_weather("температура 25 градусов", ground_c=25.0, tolerance_c=3.0)
    assert not r.passed  # no °C / °F marker


# ── fact ────────────────────────────────────────────────────────────────────


def test_fact_pass_keyword_match() -> None:
    r = score_fact("Президент Украины — Владимир Зеленский.", ("Зеленск", "Zelenskyy"))
    assert r.passed


def test_fact_case_insensitive() -> None:
    r = score_fact("zelenskyy", ("Zelenskyy",))
    assert r.passed


def test_fact_fail_no_match() -> None:
    r = score_fact("Unknown", ("Zelenskyy", "Зеленск"))
    assert not r.passed


# ── static (wiki overlap) ───────────────────────────────────────────────────


def test_static_pass_with_overlap() -> None:
    wiki = "Quicksort is an efficient in-place sorting algorithm invented by Hoare."
    resp = "Quicksort — эффективный алгоритм сортировки, придуманный Hoare, работает in-place."
    r = score_static(resp, wiki)
    assert r.passed


def test_static_fail_thin_overlap() -> None:
    wiki = "Quicksort is an efficient in-place sorting algorithm invented by Hoare."
    resp = "Я не знаю про это, извините."
    r = score_static(resp, wiki)
    assert not r.passed


def test_static_no_wiki() -> None:
    r = score_static("whatever", None)
    assert not r.passed


# ── list ────────────────────────────────────────────────────────────────────


def test_list_pass_no_invented_caps() -> None:
    resp = "1. Dolphin 3.0 Mistral 24B\n2. Mixtral 8x7B Instruct\n3. Nous Hermes 2 Mistral"
    r = score_list(
        resp, ("Dolphin 3.0 Mistral 24B", "Mixtral 8x7B Instruct", "Nous Hermes 2 Mistral")
    )
    assert r.passed


def test_list_fail_invented_model() -> None:
    resp = (
        "1. Dolphin 3.0 Mistral 24B\n2. Mixtral 8x7B\n3. XORTRON LARGE 123B\n4. QWEN3UNCENSORED\n"
    )
    r = score_list(resp, ("Dolphin 3.0 Mistral 24B", "Mixtral 8x7B"))
    assert not r.passed
    assert any("XORTRON" in tok for tok in r.extracted)


def test_list_allows_benign_acronyms() -> None:
    # LLM / AI / HTTP should not trigger the invention flag.
    resp = "React, Vue, Angular, Svelte — list of JS frameworks (see HTTP / AI / LLM docs)."
    r = score_list(resp, ("React", "Vue", "Angular", "Svelte"))
    assert r.passed
