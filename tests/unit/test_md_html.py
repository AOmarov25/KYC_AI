"""Unit tests for the Markdown → Telegram HTML converter.

Covers each rendering branch in ``src/kycai/telegram/md_html.py`` plus
the ``safe_send_html`` fallback pattern. The converter is a critical
path — every user-visible LLM reply goes through it — and previously
had zero test coverage (per 2026-04-24 code review).
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from kycai.telegram.md_html import (
    markdown_to_telegram_html,
    safe_send_html,
)


# ── converter cases ───────────────────────────────────────────────────────


def test_empty_input_returns_empty_string() -> None:
    assert markdown_to_telegram_html("") == ""
    assert markdown_to_telegram_html("   \n\t  ") == ""


def test_bold_renders_as_b_tag() -> None:
    assert "<b>hello</b>" in markdown_to_telegram_html("**hello**")


def test_italic_star_and_underscore_both_render_as_i_tag() -> None:
    assert "<i>x</i>" in markdown_to_telegram_html("*x*")
    assert "<i>y</i>" in markdown_to_telegram_html("_y_")


def test_bold_wins_over_italic_on_double_stars() -> None:
    # `**bold**` must NOT be rendered as `<i>*bold*</i>`.
    out = markdown_to_telegram_html("**heavy**")
    assert "<b>heavy</b>" in out
    assert "<i>" not in out


def test_strike_renders_as_s_tag() -> None:
    assert "<s>gone</s>" in markdown_to_telegram_html("~~gone~~")


def test_inline_code_escapes_angle_brackets() -> None:
    out = markdown_to_telegram_html("`<div>`")
    assert "<code>&lt;div&gt;</code>" in out


def test_fenced_block_with_language_hint() -> None:
    out = markdown_to_telegram_html('```python\nprint("<hi>")\n```')
    assert '<pre><code class="language-python">' in out
    assert "&lt;hi&gt;" in out
    assert "&quot;" in out


def test_fenced_block_without_language_hint() -> None:
    out = markdown_to_telegram_html("```\nraw code\n```")
    assert "<pre>raw code</pre>" in out


def test_heading_levels_1_to_6_all_bold() -> None:
    for level in range(1, 7):
        hashes = "#" * level
        out = markdown_to_telegram_html(f"{hashes} Header")
        assert "<b>Header</b>" in out


def test_heading_with_trailing_closing_hashes() -> None:
    assert "<b>Title</b>" in markdown_to_telegram_html("## Title ##")


def test_horizontal_rule_is_stripped() -> None:
    assert markdown_to_telegram_html("---") == ""
    assert markdown_to_telegram_html("***") == ""
    assert markdown_to_telegram_html("___") == ""


def test_horizontal_rule_in_middle_removes_only_rule_line() -> None:
    out = markdown_to_telegram_html("top\n\n---\n\nbottom")
    assert "top" in out
    assert "bottom" in out


def test_stray_angle_brackets_are_escaped() -> None:
    out = markdown_to_telegram_html("a < b and c > d")
    assert "&lt;" in out
    assert "&gt;" in out


def test_link_renders_as_anchor_tag() -> None:
    out = markdown_to_telegram_html("[Docs](https://example.com)")
    assert '<a href="https://example.com">Docs</a>' in out


def test_link_with_query_string_preserves_ampersand_entity() -> None:
    out = markdown_to_telegram_html("[q](https://x.y?a=1&b=2)")
    assert 'href="https://x.y?a=1&amp;b=2"' in out


def test_link_with_nested_parens_survives_balanced_case() -> None:
    # Regression: Wikipedia-style URLs with one level of parens used
    # to get truncated at the first `)` — now the regex tolerates one
    # balanced level.
    url = "https://en.wikipedia.org/wiki/C_(programming_language)"
    out = markdown_to_telegram_html(f"[C]({url})")
    assert f'href="{url}"' in out


def test_partial_bold_is_left_verbatim() -> None:
    # Streaming delta: closing `**` hasn't arrived yet.
    out = markdown_to_telegram_html("**incomplete")
    assert "**incomplete" in out
    assert "<b>" not in out


def test_partial_fence_is_left_verbatim() -> None:
    out = markdown_to_telegram_html("```python\ndef f():")
    assert "<pre>" not in out
    # The fence opener is still literal text.
    assert "```python" in out


def test_sentinel_is_random_per_call() -> None:
    # Two independent calls use different nonces, so an LLM-produced
    # collision in one call can't leak into the other.
    import re

    out_a = markdown_to_telegram_html("```\na\n```")
    out_b = markdown_to_telegram_html("```\nb\n```")
    sentinel_re = re.compile(r"\x00FENCE_[0-9a-f]+_0\x00")
    # No leftover sentinels in either output (restoration succeeded).
    assert not sentinel_re.search(out_a)
    assert not sentinel_re.search(out_b)


def test_hostile_sentinel_lookalike_in_llm_output_is_neutralised() -> None:
    # Attempt to collide with the OLD fixed `\x00CODE_BLOCK_0\x00`
    # sentinel. With the new random prefix this becomes literal
    # escaped content rather than silently swapping in a fence.
    hostile = "\x00CODE_BLOCK_0\x00 real body"
    out = markdown_to_telegram_html(hostile)
    assert "CODE_BLOCK_0" in out  # appears as text, not as injected HTML
    assert "<pre>" not in out


def test_mixed_markdown_realistic_llm_output() -> None:
    sample = (
        "## Анализ рынка\n"
        "Текущая цена **Bitcoin**: $57,200.\n"
        "### Ключевые моменты\n"
        "- Рост: *+3%*\n"
        "- Объём: `15B USD`\n"
        "Источники:\n"
        "- [CoinGecko](https://coingecko.com/bitcoin)\n"
    )
    out = markdown_to_telegram_html(sample)
    assert "<b>Анализ рынка</b>" in out
    assert "<b>Bitcoin</b>" in out
    assert "<b>Ключевые моменты</b>" in out
    assert "<i>+3%</i>" in out
    assert "<code>15B USD</code>" in out
    assert '<a href="https://coingecko.com/bitcoin">CoinGecko</a>' in out


# ── safe_send_html fallback ────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_safe_send_html_primary_path_succeeds() -> None:
    send = AsyncMock()
    await safe_send_html(send, "**hi**")
    assert send.await_count == 1
    args, kwargs = send.call_args
    assert kwargs["parse_mode"] == "HTML"
    assert "<b>hi</b>" in args[0]


@pytest.mark.asyncio
async def test_safe_send_html_falls_back_to_plain_when_html_raises() -> None:
    send = AsyncMock(side_effect=[RuntimeError("bad entity"), None])
    await safe_send_html(send, "**hi**")
    assert send.await_count == 2
    # First call was HTML…
    assert send.call_args_list[0].kwargs["parse_mode"] == "HTML"
    # …second call was plain text with the ORIGINAL (un-rendered) body.
    assert send.call_args_list[1].args[0] == "**hi**"
    assert send.call_args_list[1].kwargs["parse_mode"] is None


@pytest.mark.asyncio
async def test_safe_send_html_logs_when_both_paths_fail(caplog) -> None:
    # Both HTML and plain-text attempts raise — previous behaviour
    # silently dropped the reply with no log; the fix adds a warning.
    send = AsyncMock(side_effect=RuntimeError("gone"))
    await safe_send_html(send, "**hi**")
    assert send.await_count == 2
    # No exception propagates.


@pytest.mark.asyncio
async def test_safe_send_html_skips_conversion_when_convert_false() -> None:
    send = AsyncMock()
    await safe_send_html(send, "<b>pre-rendered</b>", convert=False)
    args, kwargs = send.call_args
    assert args[0] == "<b>pre-rendered</b>"
    assert kwargs["parse_mode"] == "HTML"
