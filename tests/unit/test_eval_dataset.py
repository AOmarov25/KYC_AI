"""Phase 6A — golden dataset shape/integrity tests."""

from __future__ import annotations

from collections import Counter

from kycai.eval.dataset import (
    CRYPTO_CASES,
    FACT_CASES,
    LIST_CASES,
    STATIC_CASES,
    WEATHER_CASES,
    EvalCase,
    GoldenDataset,
    all_cases,
)


def test_total_count_is_40() -> None:
    assert len(all_cases()) == 40


def test_category_distribution() -> None:
    by_cat = Counter(c.category for c in all_cases())
    assert by_cat == {
        "crypto": 10,
        "weather": 10,
        "fact": 8,
        "static": 6,
        "list": 6,
    }


def test_ids_are_unique() -> None:
    ids = [c.id for c in all_cases()]
    assert len(ids) == len(set(ids)), "duplicate case ids in dataset"


def test_crypto_cases_have_tolerance() -> None:
    for c in CRYPTO_CASES:
        assert c.tolerance == 0.05
        assert isinstance(c.ground_truth, str)  # coin_id


def test_weather_cases_carry_lat_lon() -> None:
    for c in WEATHER_CASES:
        assert c.tolerance == 3.0
        assert isinstance(c.ground_truth, tuple)
        assert len(c.ground_truth) == 2
        lat, lon = c.ground_truth
        assert -90 <= lat <= 90
        assert -180 <= lon <= 180


def test_fact_cases_have_keyword_tuple() -> None:
    for c in FACT_CASES:
        assert isinstance(c.ground_truth, tuple)
        assert all(isinstance(k, str) and k for k in c.ground_truth)


def test_static_cases_have_wikipedia_titles() -> None:
    for c in STATIC_CASES:
        assert isinstance(c.ground_truth, str)
        assert c.ground_truth
        assert " " not in c.ground_truth  # wiki canonical titles use underscores


def test_list_cases_have_exact_items() -> None:
    for c in LIST_CASES:
        assert isinstance(c.ground_truth, tuple)
        assert len(c.ground_truth) >= 3


def test_by_category_filter() -> None:
    ds = GoldenDataset()
    assert len(ds.by_category("crypto")) == 10
    assert len(ds.by_category("weather")) == 10
    assert len(ds.by_category("fact")) == 8


def test_evalcase_immutable() -> None:
    import dataclasses

    import pytest

    c = EvalCase("x", "q", "crypto", "bitcoin", 0.05)
    with pytest.raises(dataclasses.FrozenInstanceError):
        c.query = "hacked"  # type: ignore[misc]
