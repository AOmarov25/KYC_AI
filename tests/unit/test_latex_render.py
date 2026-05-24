"""Unit tests for the LaTeX → Telegram-readable plain text renderer.

Covers each construct in ``src/kycai/telegram/latex_render.py`` plus
the integration with ``markdown_to_telegram_html`` (math inside code
must stay raw; math in prose must render; HTML escaping preserved).
"""

from __future__ import annotations

import pytest

from kycai.telegram.latex_render import render_latex_in_text
from kycai.telegram.md_html import markdown_to_telegram_html


# ── direct latex_render unit cases ────────────────────────────────────────


def test_passthrough_when_no_math_markers() -> None:
    assert render_latex_in_text("hello world") == "hello world"
    assert render_latex_in_text("") == ""


def test_inline_dollar_with_frac_and_sqrt() -> None:
    # The exact regression case the user reported.
    out = render_latex_in_text(r"≈ $\frac{2}{\sqrt{3}}$ (≈1.08)")
    assert out == "≈ (2)/(√(3)) (≈1.08)"


def test_inline_paren_delimiter() -> None:
    out = render_latex_in_text(r"x = \(\frac{1}{2}\)")
    assert out == "x = (1)/(2)"


def test_block_dollar_delimiter() -> None:
    out = render_latex_in_text(r"$$E = mc^2$$")
    assert "E = mc²" in out


def test_block_bracket_delimiter() -> None:
    out = render_latex_in_text(r"\[\int_0^\infty e^{-x} dx = 1\]")
    assert "∫" in out and "∞" in out and "e⁻ˣ" in out


def test_dollar_amount_left_alone() -> None:
    # $5 / $10 are currency, not math — heuristic requires a math token.
    s = "It costs $5 and $10."
    assert render_latex_in_text(s) == s


def test_nested_frac() -> None:
    out = render_latex_in_text(r"\(\frac{\frac{a}{b}}{c}\)")
    assert out == "((a)/(b))/(c)"


def test_frac_with_nested_sqrt_in_denominator() -> None:
    # Innermost \sqrt resolves first; the outer \frac then matches on
    # the next iteration once the denominator no longer has braces.
    out = render_latex_in_text(r"\(\frac{1}{1+e^{-x}}\)")
    assert out == "(1)/(1+e⁻ˣ)"


def test_sqrt_with_radix() -> None:
    out = render_latex_in_text(r"\(\sqrt[3]{x^2 + 1}\)")
    assert out == "³√(x² + 1)"


def test_super_and_subscripts_brace_form() -> None:
    out = render_latex_in_text(r"\(\sum_{i=1}^{n} a_i\)")
    assert out == "∑ᵢ₌₁ⁿ aᵢ"


def test_super_subscript_bare_form() -> None:
    out = render_latex_in_text(r"$x^2 + y_1$")
    assert out == "x² + y₁"


def test_super_with_unmappable_char_falls_back_readably() -> None:
    # ``∞`` has no Unicode superscript form. Output must remain readable
    # and must not loop ("^∞" is the idempotent fallback shape).
    out = render_latex_in_text(r"$x^\infty$")
    assert "x^∞" in out


def test_greek_letters() -> None:
    out = render_latex_in_text(r"$\alpha + \beta = \Gamma$")
    assert out == "α + β = Γ"


def test_blackboard_bold_number_sets() -> None:
    out = render_latex_in_text(r"$x \in \mathbb{R}$")
    assert out == "x ∈ ℝ"


def test_named_relations_and_operators() -> None:
    out = render_latex_in_text(r"$a \le b \neq c \approx d \cdot e$")
    assert out == "a ≤ b ≠ c ≈ d · e"


def test_left_right_size_hints_dropped() -> None:
    out = render_latex_in_text(r"$\left( a + b \right)$")
    assert out == "( a + b )"


def test_text_wrapper_passes_content() -> None:
    out = render_latex_in_text(r"$\text{volume} = \pi r^2 h$")
    assert out == "volume = π r² h"


def test_unknown_command_dropped_gracefully() -> None:
    # \foo is not in the symbol table — must not leak a backslash.
    out = render_latex_in_text(r"$x \foo y$")
    assert "\\" not in out
    assert "x" in out and "y" in out


def test_unmatched_dollar_left_verbatim() -> None:
    # Streaming partial output: closing $ hasn't arrived yet.
    s = r"partial $\frac{1"
    assert render_latex_in_text(s) == s


# ── md_html integration ──────────────────────────────────────────────────


def test_md_html_renders_inline_math() -> None:
    assert (
        markdown_to_telegram_html(r"width ≈ $\frac{2}{\sqrt{3}}$ (≈1.08)")
        == "width ≈ (2)/(√(3)) (≈1.08)"
    )


def test_md_html_keeps_code_block_math_raw() -> None:
    src = "```python\nx = 1  # $\\frac{1}{2}$\n```"
    out = markdown_to_telegram_html(src)
    assert r"$\frac{1}{2}$" in out
    assert "<pre>" in out


def test_md_html_keeps_inline_code_math_raw() -> None:
    src = r"raw `\frac{1}{2}` vs rendered $\frac{1}{2}$"
    out = markdown_to_telegram_html(src)
    assert r"<code>\frac{1}{2}</code>" in out
    assert "(1)/(2)" in out


def test_md_html_escapes_math_output() -> None:
    # Output of LaTeX conversion still flows through html.escape.
    out = markdown_to_telegram_html(r"$a < b$ and $a > b$")
    # html.escape turns < into &lt; / > into &gt;
    assert "&lt;" in out and "&gt;" in out


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
