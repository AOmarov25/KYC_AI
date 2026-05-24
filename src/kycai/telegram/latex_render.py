"""LaTeX → Telegram-readable plain text rendering.

LLMs emit math in LaTeX delimiters (``$...$``, ``$$...$$``,
``\\(...\\)``, ``\\[...\\]``). Telegram has no native math, so the raw
LaTeX leaks through verbatim and looks broken (``\\frac{2}{\\sqrt{3}}``
instead of a fraction). We do **not** need a real LaTeX parser — we
just translate the constructs LLMs actually use into inline Unicode
that renders in every Telegram client.

The output is plain text. Callers (``markdown_to_telegram_html``)
should run this *after* extracting fenced/inline code blocks (math
inside code stays raw) and *before* ``html.escape`` (the Unicode
output then flows through the same escaping the rest of the prose
gets).
"""

from __future__ import annotations

import re
from typing import Final

# --- character maps ----------------------------------------------------------
# Unicode super/subscripts are partial alphabets — letters without a
# combining form fall back to ``^(…)`` / ``_(…)`` in :func:`_to_super`
# / :func:`_to_sub`.

_SUPER: Final[dict[str, str]] = {
    "0": "⁰", "1": "¹", "2": "²", "3": "³", "4": "⁴",
    "5": "⁵", "6": "⁶", "7": "⁷", "8": "⁸", "9": "⁹",
    "+": "⁺", "-": "⁻", "=": "⁼", "(": "⁽", ")": "⁾",
    "a": "ᵃ", "b": "ᵇ", "c": "ᶜ", "d": "ᵈ", "e": "ᵉ", "f": "ᶠ",
    "g": "ᵍ", "h": "ʰ", "i": "ⁱ", "j": "ʲ", "k": "ᵏ", "l": "ˡ",
    "m": "ᵐ", "n": "ⁿ", "o": "ᵒ", "p": "ᵖ", "r": "ʳ", "s": "ˢ",
    "t": "ᵗ", "u": "ᵘ", "v": "ᵛ", "w": "ʷ", "x": "ˣ", "y": "ʸ",
    "z": "ᶻ",
    "A": "ᴬ", "B": "ᴮ", "D": "ᴰ", "E": "ᴱ", "G": "ᴳ", "H": "ᴴ",
    "I": "ᴵ", "J": "ᴶ", "K": "ᴷ", "L": "ᴸ", "M": "ᴹ", "N": "ᴺ",
    "O": "ᴼ", "P": "ᴾ", "R": "ᴿ", "T": "ᵀ", "U": "ᵁ", "V": "ⱽ",
    "W": "ᵂ",
}

_SUB: Final[dict[str, str]] = {
    "0": "₀", "1": "₁", "2": "₂", "3": "₃", "4": "₄",
    "5": "₅", "6": "₆", "7": "₇", "8": "₈", "9": "₉",
    "+": "₊", "-": "₋", "=": "₌", "(": "₍", ")": "₎",
    "a": "ₐ", "e": "ₑ", "h": "ₕ", "i": "ᵢ", "j": "ⱼ", "k": "ₖ",
    "l": "ₗ", "m": "ₘ", "n": "ₙ", "o": "ₒ", "p": "ₚ", "r": "ᵣ",
    "s": "ₛ", "t": "ₜ", "u": "ᵤ", "v": "ᵥ", "x": "ₓ",
}


def _to_super(body: str) -> str:
    if body and all(c in _SUPER for c in body):
        return "".join(_SUPER[c] for c in body)
    # Fallback keeps the ``^`` notation — readable, and idempotent so
    # the bare-superscript regex won't match again on the same span.
    return f"^{body}" if len(body) == 1 else f"^({body})"


def _to_sub(body: str) -> str:
    if body and all(c in _SUB for c in body):
        return "".join(_SUB[c] for c in body)
    return f"_{body}" if len(body) == 1 else f"_({body})"


# --- named symbols (longest-first to avoid \\sigma matching \\sig) -----------

_SYMBOLS: Final[dict[str, str]] = {
    # lowercase Greek
    r"\alpha": "α", r"\beta": "β", r"\gamma": "γ", r"\delta": "δ",
    r"\epsilon": "ε", r"\varepsilon": "ε", r"\zeta": "ζ", r"\eta": "η",
    r"\theta": "θ", r"\vartheta": "ϑ", r"\iota": "ι", r"\kappa": "κ",
    r"\lambda": "λ", r"\mu": "μ", r"\nu": "ν", r"\xi": "ξ", r"\pi": "π",
    r"\varpi": "ϖ", r"\rho": "ρ", r"\varrho": "ϱ", r"\sigma": "σ",
    r"\varsigma": "ς", r"\tau": "τ", r"\upsilon": "υ", r"\phi": "φ",
    r"\varphi": "φ", r"\chi": "χ", r"\psi": "ψ", r"\omega": "ω",
    # uppercase Greek
    r"\Gamma": "Γ", r"\Delta": "Δ", r"\Theta": "Θ", r"\Lambda": "Λ",
    r"\Xi": "Ξ", r"\Pi": "Π", r"\Sigma": "Σ", r"\Upsilon": "Υ",
    r"\Phi": "Φ", r"\Psi": "Ψ", r"\Omega": "Ω",
    # operators / relations
    r"\infty": "∞", r"\partial": "∂", r"\nabla": "∇",
    r"\sum": "∑", r"\prod": "∏", r"\coprod": "∐",
    r"\int": "∫", r"\iint": "∬", r"\iiint": "∭", r"\oint": "∮",
    r"\pm": "±", r"\mp": "∓", r"\times": "×", r"\div": "÷",
    r"\cdot": "·", r"\cdots": "⋯", r"\ldots": "…", r"\dots": "…",
    r"\vdots": "⋮", r"\ddots": "⋱",
    r"\to": "→", r"\rightarrow": "→", r"\leftarrow": "←",
    r"\Rightarrow": "⇒", r"\Leftarrow": "⇐", r"\Leftrightarrow": "⇔",
    r"\leftrightarrow": "↔", r"\mapsto": "↦",
    r"\implies": "⇒", r"\iff": "⇔",
    r"\leq": "≤", r"\le": "≤", r"\geq": "≥", r"\ge": "≥",
    r"\neq": "≠", r"\ne": "≠", r"\approx": "≈", r"\equiv": "≡",
    r"\sim": "∼", r"\simeq": "≃", r"\cong": "≅", r"\propto": "∝",
    r"\ll": "≪", r"\gg": "≫",
    r"\in": "∈", r"\notin": "∉", r"\ni": "∋",
    r"\subset": "⊂", r"\supset": "⊃",
    r"\subseteq": "⊆", r"\supseteq": "⊇",
    r"\cup": "∪", r"\cap": "∩", r"\setminus": "∖",
    r"\emptyset": "∅", r"\varnothing": "∅",
    r"\forall": "∀", r"\exists": "∃", r"\nexists": "∄",
    r"\neg": "¬", r"\lnot": "¬",
    r"\land": "∧", r"\wedge": "∧", r"\lor": "∨", r"\vee": "∨",
    r"\angle": "∠", r"\perp": "⊥", r"\parallel": "∥",
    r"\degree": "°", r"\circ": "∘",
    r"\hbar": "ℏ", r"\ell": "ℓ", r"\Re": "ℜ", r"\Im": "ℑ",
    r"\aleph": "ℵ", r"\beth": "ℶ",
    # number sets
    r"\mathbb{R}": "ℝ", r"\mathbb{N}": "ℕ", r"\mathbb{Z}": "ℤ",
    r"\mathbb{Q}": "ℚ", r"\mathbb{C}": "ℂ", r"\mathbb{P}": "ℙ",
    r"\R": "ℝ", r"\N": "ℕ", r"\Z": "ℤ", r"\Q": "ℚ", r"\C": "ℂ",
    # spacing & line break
    r"\quad": "  ", r"\qquad": "    ",
    r"\,": " ", r"\;": " ", r"\:": " ", r"\!": "", r"\ ": " ",
    r"\\": "\n",
    # accents / brackets we strip (kept here so the strip pass below
    # doesn't fall back to "drop the whole command"). \left\{ etc. are
    # handled by the dedicated pass.
    r"\lvert": "|", r"\rvert": "|", r"\lVert": "‖", r"\rVert": "‖",
    r"\langle": "⟨", r"\rangle": "⟩",
    r"\lceil": "⌈", r"\rceil": "⌉", r"\lfloor": "⌊", r"\rfloor": "⌋",
}


# --- regexes -----------------------------------------------------------------

# Outer math delimiters. ``$...$`` is ambiguous with currency, so we
# also require that the body looks math-ish (contains a backslash
# command, ``^``, ``_`` or ``{``) before treating it as math; otherwise
# ``$5 vs $10`` would be eaten.
_MATH_BLOCK_RE = re.compile(
    r"\\\[(.+?)\\\]|\$\$(.+?)\$\$",
    flags=re.DOTALL,
)
_MATH_INLINE_RE = re.compile(
    r"\\\((.+?)\\\)|\$([^\n$]+?)\$",
    flags=re.DOTALL,
)

_FRAC_RE = re.compile(r"\\d?frac\{([^{}]*)\}\{([^{}]*)\}")
_SQRT_RE = re.compile(r"\\sqrt(?:\[([^\[\]]*)\])?\{([^{}]*)\}")
_SUP_BRACE_RE = re.compile(r"\^\{([^{}]+)\}")
_SUB_BRACE_RE = re.compile(r"_\{([^{}]+)\}")
# Bare super/sub: ``x^2`` / ``x_i``. We accept any single non-special
# char (Greek, Unicode, fallback symbols) so a prior pass that turned
# ``\\infty`` → ``∞`` still gets ``^∞`` rendered correctly. Run only
# once at the end so the idempotent fallback can't loop back through.
_SUP_BARE_RE = re.compile(r"\^([^\s{}^_$\\])")
_SUB_BARE_RE = re.compile(r"_([^\s{}^_$\\])")
_LEFT_RE = re.compile(r"\\left([(\[{|.])")
_RIGHT_RE = re.compile(r"\\right([)\]}|.])")
# \text{foo}, \mathrm{foo}, \mathbf{foo}, \mathit{foo}, \operatorname{foo}
_FONT_RE = re.compile(
    r"\\(?:text|mathrm|mathit|mathbf|mathsf|mathtt|mathcal|operatorname)\{([^{}]*)\}"
)
# strip an unknown \command (preserves a following brace group's content)
_UNKNOWN_CMD_RE = re.compile(r"\\[a-zA-Z]+\*?")


def _looks_like_math(body: str) -> bool:
    """Heuristic: only treat ambiguous ``$...$`` as math if it contains
    something that can't be a price tag."""
    return any(token in body for token in ("\\", "^", "_", "{"))


_SYMBOLS_SORTED: Final[list[tuple[str, str]]] = sorted(
    _SYMBOLS.items(), key=lambda kv: -len(kv[0])
)


def _sqrt_repl(match: re.Match[str]) -> str:
    radix = (match.group(1) or "").strip()
    inner = match.group(2).strip()
    prefix = _to_super(radix) if radix else ""
    return f"{prefix}√({inner})"


def _convert_math_body(body: str) -> str:
    """Translate a chunk of LaTeX math source to Telegram-friendly text."""
    s = body.strip()

    # \left( … \right ) and font wrappers — drop the size hint /
    # styling, pass the content through.
    s = _LEFT_RE.sub(r"\1", s)
    s = _RIGHT_RE.sub(r"\1", s)
    s = _FONT_RE.sub(r"\1", s)

    # Iterate inside-out until stable. Each pass:
    #   * resolves the innermost \\frac{...}{...} (parens around args)
    #   * resolves \\sqrt[n]{x} / \\sqrt{x}
    #   * collapses brace-form ^{...} and _{...} super/subscripts
    #   * substitutes named symbols
    # because each transformation strips one layer of braces, the next
    # iteration can match a previously-nested construct.
    for _ in range(20):
        new = _FRAC_RE.sub(
            lambda m: f"({m.group(1).strip()})/({m.group(2).strip()})", s
        )
        new = _SQRT_RE.sub(_sqrt_repl, new)
        new = _SUP_BRACE_RE.sub(lambda m: _to_super(m.group(1).strip()), new)
        new = _SUB_BRACE_RE.sub(lambda m: _to_sub(m.group(1).strip()), new)
        for token, glyph in _SYMBOLS_SORTED:
            if token in new:
                new = new.replace(token, glyph)
        if new == s:
            break
        s = new

    # Bare super/subscripts (``x^2`` / ``a_i``) run exactly once at the
    # end. The fallback ``_to_super`` shape (``^body``) would otherwise
    # be re-matched on the next iteration.
    s = _SUP_BARE_RE.sub(lambda m: _to_super(m.group(1)), s)
    s = _SUB_BARE_RE.sub(lambda m: _to_sub(m.group(1)), s)

    # Drop any leftover \command — a malformed input shouldn't leak
    # raw backslashes to the user.
    s = _UNKNOWN_CMD_RE.sub("", s)

    # Flatten remaining ``{x}`` groups (LaTeX uses them for grouping
    # only — no semantic meaning by themselves).
    for _ in range(4):
        new = re.sub(r"\{([^{}]*)\}", r"\1", s)
        if new == s:
            break
        s = new

    s = re.sub(r"[ \t]+", " ", s).strip()
    return s


def render_latex_in_text(text: str) -> str:
    """Replace LaTeX math spans in *text* with Unicode plain text.

    Handles ``\\[...\\]``, ``$$...$$`` (block), ``\\(...\\)`` and
    ``$...$`` (inline). Block math is wrapped on its own line; inline
    math is substituted in place. Non-math input is returned unchanged.

    Safe to call on streaming partial output: an unclosed ``$`` simply
    won't match and is left verbatim until the closing delimiter
    arrives.
    """
    if not text or ("\\" not in text and "$" not in text):
        return text

    def _block(m: re.Match[str]) -> str:
        body = m.group(1) if m.group(1) is not None else m.group(2)
        return f"\n{_convert_math_body(body)}\n"

    def _inline(m: re.Match[str]) -> str:
        # Group 1 is from \(...\) (always math), group 2 is from $...$
        # (ambiguous — only convert when it looks like math).
        if m.group(1) is not None:
            body = m.group(1)
        else:
            body = m.group(2)
            if not _looks_like_math(body):
                return m.group(0)
        return _convert_math_body(body)

    out = _MATH_BLOCK_RE.sub(_block, text)
    out = _MATH_INLINE_RE.sub(_inline, out)
    return out


__all__ = ["render_latex_in_text"]
