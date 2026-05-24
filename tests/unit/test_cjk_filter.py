"""Unit tests for the CJK-leakage filter.

Covers the patterns the abliterated Qwen models actually leak in
production logs, plus the negative cases (genuine Chinese reply,
short input, code block) that must pass through unchanged.
"""

from __future__ import annotations

import pytest

from kycai.telegram.cjk_filter import filter_cjk_leakage
from kycai.telegram.md_html import markdown_to_telegram_html


# ── direct filter ───────────────────────────────────────────────────────────


def test_passthrough_when_no_cjk() -> None:
    s = "Простой русский текст без иероглифов."
    assert filter_cjk_leakage(s) == s


def test_replaces_qianzhe_in_russian_prose() -> None:
    # The exact regression the user reported.
    src = (
        "Пара протоколов BB84 и E91 — 前者 использует поляризацию "
        "одиночных фотонов с базисами измерения, второй опирается на "
        "запутанность пар и проверку неравенств Белла."
    )
    out = filter_cjk_leakage(src)
    assert "前者" not in out
    assert "первый" in out
    # Surrounding sentence intact.
    assert "BB84" in out and "запутанность" in out


def test_replaces_houzhe_in_russian_prose() -> None:
    src = (
        "Если первый алгоритм работает за O(n log n), то 后者 уже "
        "квадратичный — это критично для больших входов."
    )
    out = filter_cjk_leakage(src)
    assert "后者" not in out
    assert "второй" in out


def test_replaces_multiple_particles_in_one_pass() -> None:
    src = (
        "Эта схема надёжна, 因此 мы её и используем; 但是 нужно учесть "
        "ограничение по памяти, 然后 оптимизировать."
    )
    out = filter_cjk_leakage(src)
    for token in ("因此", "但是", "然后"):
        assert token not in out
    assert "поэтому" in out
    assert "однако" in out
    assert "затем" in out


def test_english_target_uses_english_replacements() -> None:
    src = (
        "BB84 and E91 are the two protocols — 前者 uses polarisation, "
        "the latter relies on entanglement and Bell-inequality checks."
    )
    out = filter_cjk_leakage(src)
    assert "前者" not in out
    assert "the former" in out


def test_unmapped_cjk_stripped_to_space() -> None:
    # Threshold is 20 non-CJK letters — pad with enough Russian so the
    # classifier engages.
    src = (
        "Этот алгоритм 算法 работает за линейное время и потребляет "
        "минимум памяти."
    )
    out = filter_cjk_leakage(src)
    assert "算法" not in out
    # No double spaces, no awkward orphan punctuation.
    assert "  " not in out
    assert "алгоритм" in out and "работает" in out


def test_genuine_chinese_reply_left_alone() -> None:
    # A user actually asking in Chinese — the model should be
    # allowed to answer in Chinese.
    src = "BB84协议使用单光子的偏振态来传输量子比特。"
    assert filter_cjk_leakage(src) == src


def test_short_input_left_alone() -> None:
    # Below the classification threshold; we don't have enough
    # context to be sure CJK is leakage.
    assert filter_cjk_leakage("Hi 前者 ok") == "Hi 前者 ok"


def test_empty_input() -> None:
    assert filter_cjk_leakage("") == ""
    assert filter_cjk_leakage(None) is None  # type: ignore[arg-type]


def test_filter_is_idempotent() -> None:
    src = "Использую 前者 и 后者 в одном предложении про BB84/E91."
    once = filter_cjk_leakage(src)
    twice = filter_cjk_leakage(once)
    assert once == twice


# ── md_html integration ────────────────────────────────────────────────────


def test_md_html_strips_cjk_leakage_in_prose() -> None:
    src = (
        "Пара протоколов BB84 и E91 — 前者 использует поляризацию, "
        "второй опирается на запутанность пар."
    )
    out = markdown_to_telegram_html(src)
    assert "前者" not in out
    assert "первый" in out


def test_md_html_keeps_cjk_inside_code_block() -> None:
    # A code example that legitimately includes Chinese — must survive.
    src = (
        "Вот пример:\n"
        "```python\n"
        "label = '前者'  # comment in chinese\n"
        "```\n"
        "Дальше идёт обычный русский текст с нормальной длиной чтобы "
        "пройти классификатор языка."
    )
    out = markdown_to_telegram_html(src)
    # Inside the code block, CJK survives.
    assert "前者" in out
    # And the surrounding prose is unchanged.
    assert "Дальше идёт" in out


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
