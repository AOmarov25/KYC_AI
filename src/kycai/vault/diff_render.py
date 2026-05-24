"""Unified diff rendering for Telegram MarkdownV2 — Phase 8C.

User UX choice: addition lines are bold (``*+ text*``), deletion lines are
italic (``_- text_``), context lines are rendered plain. Diff output is
paginated at ~1500 characters so every page stays well under Telegram's
4096-character MarkdownV2 limit with room for the conflict header and
inline keyboard serialization overhead.
"""
from __future__ import annotations

import difflib
from dataclasses import dataclass


MAX_DIFF_CHARS_PER_PAGE = 1500


# MarkdownV2 special characters — these MUST be escaped in literal text per
# https://core.telegram.org/bots/api#markdownv2-style. Any unescaped
# occurrence triggers a 400 Bad Request from the Bot API, so a single
# missed character anywhere in the diff kills the whole message.
_MDV2_SPECIALS = set(r"_*[]()~`>#+-=|{}.!\\")


def escape_mdv2(text: str) -> str:
    """Escape MarkdownV2 special characters in literal text.

    Backslash is included in the special set so pre-escaped input is
    double-escaped correctly (idempotent pass-through is *not* desired —
    callers must pass raw text).
    """
    parts: list[str] = []
    for ch in text:
        if ch in _MDV2_SPECIALS:
            parts.append("\\" + ch)
        else:
            parts.append(ch)
    return "".join(parts)


@dataclass
class DiffPage:
    """One paginated slice of a unified diff, ready for send_message."""

    page_num: int
    total_pages: int
    content: str  # already MarkdownV2-formatted


def _paginate(formatted_lines: list[str]) -> list[str]:
    pages: list[str] = []
    current: list[str] = []
    size = 0
    for ln in formatted_lines:
        # +1 accounts for the newline that will join lines later
        if size + len(ln) + 1 > MAX_DIFF_CHARS_PER_PAGE and current:
            pages.append("\n".join(current))
            current = [ln]
            size = len(ln) + 1
        else:
            current.append(ln)
            size += len(ln) + 1
    if current:
        pages.append("\n".join(current))
    return pages


def render_unified_diff(
    base: str,
    incoming: str,
    label_base: str = "ваша версия",
    label_incoming: str = "текущая версия",
) -> list[DiffPage]:
    """Produce a MarkdownV2-formatted unified diff, paginated.

    * ``---``/``+++`` headers and ``@@`` hunk markers render inside
      backticks (inline code) so Markdown specials inside them are
      pass-through safe.
    * Addition lines (``+foo``) render as ``*\\+foo*`` — bold.
    * Deletion lines (``-foo``) render as ``_\\-foo_`` — italic.
    * Context lines (starting with ``' '``) render plain, escaped.

    Empty diffs return ``[]`` so callers can detect no-op updates.
    """
    base_lines = base.splitlines()
    incoming_lines = incoming.splitlines()

    diff_lines = list(
        difflib.unified_diff(
            base_lines,
            incoming_lines,
            fromfile=label_base,
            tofile=label_incoming,
            lineterm="",
            n=3,
        )
    )
    if not diff_lines:
        return []

    formatted: list[str] = []
    for line in diff_lines:
        if line.startswith("---") or line.startswith("+++"):
            formatted.append(f"`{escape_mdv2(line)}`")
        elif line.startswith("@@"):
            formatted.append(f"`{escape_mdv2(line)}`")
        elif line.startswith("+"):
            body = line[1:]
            formatted.append(f"*\\+{escape_mdv2(body)}*")
        elif line.startswith("-"):
            body = line[1:]
            formatted.append(f"_\\-{escape_mdv2(body)}_")
        else:
            formatted.append(escape_mdv2(line))

    pages = _paginate(formatted)
    total = len(pages)
    return [
        DiffPage(page_num=i + 1, total_pages=total, content=p)
        for i, p in enumerate(pages)
    ]


def format_diff_header(
    page: DiffPage,
    expected_revision: int,
    actual_revision: int,
) -> str:
    """Render the conflict header shown above the diff on each page."""
    if page.total_pages > 1:
        page_marker = f" \\(часть {page.page_num}/{page.total_pages}\\)"
    else:
        page_marker = ""
    return (
        f"⚠️ *Обнаружен конфликт версии*: ваша rev\\={expected_revision}, "
        f"текущая rev\\={actual_revision}{page_marker}"
    )


__all__ = [
    "DiffPage",
    "MAX_DIFF_CHARS_PER_PAGE",
    "escape_mdv2",
    "format_diff_header",
    "render_unified_diff",
]
