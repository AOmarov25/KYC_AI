"""Phase 24 — text-shape helpers used at the Telegram presentation
boundary.

Two responsibilities:

* :func:`smart_split` — splits long messages at structural
  boundaries (paragraph → heading / list-item start → line →
  sentence → word) so a 12 KB reply doesn't get chopped mid-word.
  Telegram-aware: never splits inside an HTML tag; never splits
  inside a ``<pre>...</pre>`` block (it bumps the cut to before
  the ``<pre>`` open).

* :func:`pipe_tables_to_pre` — converts pipe-separated Markdown
  tables to fixed-width text wrapped in ``<pre>`` so Telegram
  renders columns in alignment instead of melting them into
  prose. Telegram has no native table tag.

Both stay pure / sync / dependency-free; the pipeline glue lives
in ``md_html.markdown_to_telegram_html`` (table conversion) and the
Telegram send paths (smart_split).
"""

from __future__ import annotations

import re
from html import escape as _html_escape
from typing import Final


# ── smart_split ────────────────────────────────────────────────────────────


# Regex matching the start of a structural section we'd love to
# break before: heading, bullet, numbered-list item.
_SECTION_RE: Final[re.Pattern[str]] = re.compile(
    r"\n(?:#{1,6} |\* |- |\d+\. |\d+\) )"
)


def _find_break(text: str, max_chars: int) -> int:
    """Choose the index where to split so the first chunk is ≤
    *max_chars*. Tries hard boundaries first, falls back step by
    step. Searches the second half of the budget so we don't spit
    out tiny fragments.
    """
    lo = max(1, max_chars // 2)
    hi = max_chars

    # 1) blank line — paragraph boundary.
    idx = text.rfind("\n\n", lo, hi)
    if idx >= 0:
        return idx + 2

    # 2) heading / list-item start.
    last = -1
    for m in _SECTION_RE.finditer(text, lo, hi):
        last = m.start()
    if last >= 0:
        return last + 1   # cut before the structural marker

    # 3) any line break.
    idx = text.rfind("\n", lo, hi)
    if idx >= 0:
        return idx + 1

    # 4) sentence end.
    for sep in (". ", "! ", "? ", "… "):
        idx = text.rfind(sep, lo, hi)
        if idx >= 0:
            return idx + len(sep)

    # 5) word break.
    idx = text.rfind(" ", lo, hi)
    if idx >= 0:
        return idx + 1

    # 6) last resort — chop at the limit.
    return hi


def _shift_out_of_html_tag(text: str, cut: int) -> int:
    """If *cut* lands between ``<`` and ``>``, move it past the
    closing ``>``. Telegram's HTML parser blows up on a stray
    half-tag.
    """
    last_open = text.rfind("<", 0, cut)
    last_close = text.rfind(">", 0, cut)
    if last_open > last_close:
        # We're inside a tag — find the closing > nearby.
        next_close = text.find(">", cut)
        if next_close >= 0 and next_close - cut < 200:
            return next_close + 1
        # No close found in a sane window — fall back to BEFORE the open.
        return last_open
    return cut


_PAIRED_TAGS: Final[tuple[str, ...]] = (
    "pre", "code", "blockquote",
    "a", "b", "strong", "i", "em", "u", "s", "tg-spoiler",
)


def _shift_out_of_paired(text: str, cut: int) -> int:
    """If *cut* lands inside any open paired-tag region (``<X>``
    open with no matching ``</X>`` before *cut*), move it to BEFORE
    the open tag. Telegram refuses chunks with unbalanced HTML.
    """
    for tag in _PAIRED_TAGS:
        last_open = max(
            text.rfind(f"<{tag}>", 0, cut),
            text.rfind(f"<{tag} ", 0, cut),
        )
        last_close = text.rfind(f"</{tag}>", 0, cut)
        if last_open > last_close and last_open >= 0:
            cut = last_open
    return cut


def smart_split(text: str, max_chars: int) -> list[str]:
    """Split *text* into chunks of length ≤ *max_chars*, preferring
    structurally-natural boundaries. Telegram-aware: never splits
    inside an HTML tag or a ``<pre>`` block.

    A trivial input (≤ max_chars) is returned as a single-element
    list. Empty input → ``[""]``.
    """
    if max_chars < 64:
        # Pathological — caller shouldn't ask for tiny chunks.
        max_chars = 64
    if len(text) <= max_chars:
        return [text]

    chunks: list[str] = []
    remaining = text
    safety_iter = 0
    while len(remaining) > max_chars and safety_iter < 200:
        safety_iter += 1
        cut = _find_break(remaining, max_chars)
        cut = _shift_out_of_html_tag(remaining, cut)
        cut = _shift_out_of_paired(remaining, cut)
        if cut <= 0:
            # Couldn't find any good cut; fall back to the limit
            # to avoid an infinite loop.
            cut = max_chars
        head = remaining[:cut].rstrip()
        if not head:
            # Pathological — bail with hard cut so we don't loop.
            head = remaining[:max_chars]
            cut = max_chars
        chunks.append(head)
        remaining = remaining[cut:].lstrip("\n")
    if remaining:
        chunks.append(remaining)
    return chunks or [text]


# ── pipe_tables_to_pre ─────────────────────────────────────────────────────


_TABLE_LINE_RE: Final[re.Pattern[str]] = re.compile(
    r"^\s*\|.+\|\s*$"
)
_TABLE_SEP_RE: Final[re.Pattern[str]] = re.compile(
    r"^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)*\|?\s*$"
)


def _split_pipe_row(line: str) -> list[str]:
    """``| a | b | c |`` → ``['a', 'b', 'c']`` (handles trailing /
    leading pipe + whitespace)."""
    stripped = line.strip().strip("|")
    return [c.strip() for c in stripped.split("|")]


def pipe_tables_to_pre(text: str) -> str:
    """Convert every Markdown pipe-table in *text* into a fixed-
    width ``<pre>`` block aligned by computed column widths. Tables
    that lack a separator row are left alone (some prose just uses
    pipes as visual separators).

    The output is NOT html.escape'd — the caller is expected to
    treat the resulting ``<pre>`` block as already-safe HTML
    (we escape table contents ourselves before wrapping).
    """
    if "|" not in text:
        return text
    lines = text.split("\n")
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        # Need a header line followed by a separator row.
        if (
            i + 1 < len(lines)
            and _TABLE_LINE_RE.match(line)
            and _TABLE_SEP_RE.match(lines[i + 1])
        ):
            rows = [_split_pipe_row(line)]
            i += 2   # consume header + separator
            while i < len(lines) and _TABLE_LINE_RE.match(lines[i]):
                rows.append(_split_pipe_row(lines[i]))
                i += 1

            # Compute column widths off the longest row.
            n_cols = max(len(r) for r in rows)
            widths = [0] * n_cols
            for r in rows:
                for c, cell in enumerate(r):
                    if c < n_cols:
                        widths[c] = max(widths[c], len(cell))

            rendered: list[str] = []
            for row_idx, row in enumerate(rows):
                cells = [
                    (row[c] if c < len(row) else "").ljust(widths[c])
                    for c in range(n_cols)
                ]
                rendered.append("  ".join(cells).rstrip())
                if row_idx == 0:
                    sep = "  ".join("-" * w for w in widths)
                    rendered.append(sep.rstrip())

            block = _html_escape("\n".join(rendered))
            out.append(f"<pre>{block}</pre>")
            continue

        out.append(line)
        i += 1
    return "\n".join(out)


__all__ = [
    "pipe_tables_to_pre",
    "smart_split",
]
