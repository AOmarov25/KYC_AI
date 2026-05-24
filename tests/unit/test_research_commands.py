"""Unit tests for kycai.telegram.research_commands.

Focus: pure rendering / formatting helpers that don't require Telegram
or Redis. The Phase A overhaul (research-deep-overhaul.md) hardened
``_render_sources`` against HTML-injection and Telegram's byte-budget;
these tests pin the contract.
"""

from __future__ import annotations

import re

import pytest

from kycai.research import orchestrator as O
from kycai.telegram import research_commands as RC


# ── _render_sources ────────────────────────────────────────────────────────


def _candidate(
    *,
    step: int = 1,
    title: str = "Some title",
    url: str = "https://example.com/page",
    step_title: str = "Шаг",
    snippet: str = "",
) -> O.SourceCandidate:
    return O.SourceCandidate(
        step_idx=step,
        step_title=step_title,
        url=url,
        title=title,
        snippet=snippet,
    )


def test_render_sources_empty_list_returns_friendly_message() -> None:
    out = RC._render_sources([])
    assert "ничего не нашёл" in out
    assert "<a" not in out  # no broken anchor in the empty case


def test_render_sources_html_escapes_ampersand_in_url() -> None:
    """Real Google support URLs include `&hl=…&co=…`; bare `&`
    breaks Telegram's HTML entity parser."""
    bad = _candidate(
        url="https://x.test/page?a=1&b=2&c=3",
        title="Sign in to Gmail",
    )
    out = RC._render_sources([bad])
    assert "?a=1&amp;b=2&amp;c=3" in out
    # bare `&b=` must NOT survive — `&amp;` is the only acceptable form
    assert "&b=" not in out.replace("&amp;b=", "")


def test_render_sources_html_escapes_angle_brackets_in_title() -> None:
    bad = _candidate(
        title="<script>alert(1)</script>",
        url="https://x.test/",
    )
    out = RC._render_sources([bad])
    assert "<script>" not in out
    assert "&lt;script&gt;" in out


def test_render_sources_html_escapes_quote_in_url() -> None:
    """Defense-in-depth: a `"` in a URL would close the href quote
    prematurely if not escaped (would never appear in a real URL,
    but our renderer must not assume)."""
    bad = _candidate(url='https://x.test/"onload=javascript:alert(1)')
    out = RC._render_sources([bad])
    # The closing href quote must come AFTER everything dangerous
    assert 'href="https://x.test/&quot;onload' in out


def test_render_sources_byte_budget_strict() -> None:
    """64 sources with long Cyrillic titles must NOT exceed Telegram's
    HTML message byte budget. Pre-Phase-A this would crash with
    "Unclosed start tag a at byte offset 4066"."""
    cyrillic_title = "Подробное описание исследования " + "Кант Кёнигсберг " * 6
    cands = [
        _candidate(
            step=(i // 8) + 1,
            step_title=f"Тематический раздел {i // 8 + 1}",
            url=f"https://wikipedia.org/wiki/Article_{i}_{'аб' * 30}",
            title=f"{cyrillic_title} — {i}",
        )
        for i in range(64)
    ]
    out = RC._render_sources(cands)
    assert len(out.encode("utf-8")) <= 3800, (
        f"bubble exceeded byte budget: {len(out.encode('utf-8'))} bytes"
    )
    # Last line must be a closed line — never a partial <a> tag.
    open_a = len(re.findall(r"<a\s", out))
    close_a = len(re.findall(r"</a>", out))
    assert open_a == close_a, (
        f"unbalanced <a> tags: {open_a} open vs {close_a} close — "
        f"truncation chopped a tag"
    )


def test_render_sources_truncation_marker_present_when_overflow() -> None:
    cyrillic_title = "Описание " + "Тема " * 40
    cands = [
        _candidate(
            step=(i // 8) + 1,
            step_title=f"Раздел {i // 8 + 1}",
            url=f"https://example.org/{i}",
            title=f"{cyrillic_title}{i}",
        )
        for i in range(64)
    ]
    out = RC._render_sources(cands)
    assert "обрезан" in out


def test_render_sources_no_overflow_for_small_list() -> None:
    """Sanity: small lists don't trigger truncation marker."""
    cands = [
        _candidate(step=1, url=f"https://x.test/{i}", title=f"t{i}")
        for i in range(3)
    ]
    out = RC._render_sources(cands)
    assert "обрезан" not in out
    assert "Подтвердить" in out


def test_render_sources_groups_by_step_in_order() -> None:
    cands = [
        _candidate(step=2, step_title="Step Two", url="https://x.test/b", title="B"),
        _candidate(step=1, step_title="Step One", url="https://x.test/a", title="A"),
        _candidate(step=2, step_title="Step Two", url="https://x.test/c", title="C"),
    ]
    out = RC._render_sources(cands)
    pos_one = out.find("Step One")
    pos_two = out.find("Step Two")
    assert 0 <= pos_one < pos_two


def test_render_sources_caps_per_step_at_six_with_ellipsis() -> None:
    cands = [
        _candidate(step=1, url=f"https://x.test/{i}", title=f"t{i}")
        for i in range(8)
    ]
    out = RC._render_sources(cands)
    assert "…и ещё 2" in out


def test_render_sources_handles_missing_scheme_in_url() -> None:
    """Some bad provider data has scheme-less URLs. We should still
    emit a host and not crash."""
    cands = [_candidate(url="example.com/page", title="No scheme")]
    out = RC._render_sources(cands)
    assert "example.com/page" in out
    assert "<a" in out  # still rendered as a link
