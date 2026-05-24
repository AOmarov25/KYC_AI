"""Markdown → Telegram HTML converter.

Telegram's ``parse_mode=HTML`` only supports a narrow tag set:
``<b>``, ``<strong>``, ``<i>``, ``<em>``, ``<u>``, ``<s>``, ``<code>``,
``<pre>``, ``<a>``, ``<blockquote>``, ``<tg-spoiler>``.  Anything else
(and any stray ``<``, ``>``, ``&`` in LLM output) breaks the parser
and causes a ``TelegramBadRequest`` that tends to be silently swallowed
by our streaming-edit paths, leaving the user staring at the placeholder.

This module renders the common Markdown idioms produced by our LLMs
(headings, bold, italic, strike, inline code, fences, links) into
Telegram-safe HTML and escapes everything else.

Usage:

    from kycai.telegram.md_html import markdown_to_telegram_html
    html_text = markdown_to_telegram_html(llm_markdown)
    await message.answer(html_text, parse_mode="HTML")

Callers should still keep a plain-text fallback — see
``safe_send_html`` for the canonical pattern.
"""

from __future__ import annotations

import html as _html
import re
import secrets
import structlog
from contextlib import suppress
from typing import Any

from kycai.telegram.cjk_filter import filter_cjk_leakage
from kycai.telegram.latex_render import render_latex_in_text
from kycai.telegram.text_format import pipe_tables_to_pre

log = structlog.get_logger(__name__)

_FENCE_RE = re.compile(r"```([a-zA-Z0-9_+\-]*)\n?(.*?)```", flags=re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_BOLD_RE = re.compile(r"\*\*([^\n*]+)\*\*")
_ITALIC_STAR_RE = re.compile(r"(?<![A-Za-z0-9*])\*([^\n*]+)\*(?![A-Za-z0-9*])")
_ITALIC_UNDER_RE = re.compile(r"(?<![A-Za-z0-9_])_([^\n_]+)_(?![A-Za-z0-9_])")
_STRIKE_RE = re.compile(r"~~([^\n~]+)~~")
_HEADING_RE = re.compile(r"(?m)^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$")
# Horizontal rule: 3+ dashes / underscores / stars on their own line.
# Matches CommonMark semantics — LLMs that emit ``- - -`` as a visual
# separator will see it collapsed; that's correct per spec.
_HR_RE = re.compile(r"(?m)^\s{0,3}(?:-\s*){3,}$|^\s{0,3}(?:_\s*){3,}$|^\s{0,3}(?:\*\s*){3,}$")
# Link syntax — matched AFTER html.escape so the URL may contain
# ``&amp;`` etc. The URL body alternates between balanced-paren
# subgroups and non-paren chars, so Wikipedia-style
# ``C_(programming_language)`` links survive one level of nesting
# without the greedy matcher swallowing the Markdown's closing ``)``.
_LINK_RE = re.compile(
    r"\[([^\]\n]+?)\]\("
    r"(https?://(?:\([^\s)]*\)|[^\s)])*)"
    r"\)"
)


def markdown_to_telegram_html(text: str) -> str:
    """Render LLM Markdown into Telegram-safe HTML.

    The pipeline:

    1. Extract fenced code blocks — their content is escaped and
       wrapped in ``<pre><code>`` once, then replaced by a placeholder
       so other passes never touch them.
    2. Extract inline ``code`` likewise.
    3. ``html.escape`` everything that remains (neutralises stray
       ``<``, ``>``, ``&``).
    4. Drop horizontal rules.
    5. Convert links, bold, italic, strike, headings.
    6. Restore code placeholders.

    Safe to call on partial streaming content: unclosed bold markers
    or code fences are left verbatim (the Markdown regex simply doesn't
    match them) and the next edit re-renders once the closer arrives.
    """
    source = (text or "").strip()
    if not source:
        return ""

    # Per-call random sentinel — an LLM that outputs a literal
    # ``\x00CODE_BLOCK_0\x00`` string still cannot collide with our
    # placeholders because the prefix is freshly unpredictable.
    nonce = secrets.token_hex(4)
    fence_tag = f"\x00FENCE_{nonce}_{{}}\x00"
    inline_tag = f"\x00INLINE_{nonce}_{{}}\x00"

    code_blocks: list[str] = []

    def _store_fence(match: re.Match[str]) -> str:
        lang = _html.escape((match.group(1) or "").strip())
        body = _html.escape((match.group(2) or "").strip("\n"))
        block = (
            f'<pre><code class="language-{lang}">{body}</code></pre>'
            if lang
            else f"<pre>{body}</pre>"
        )
        code_blocks.append(block)
        return fence_tag.format(len(code_blocks) - 1)

    stripped = _FENCE_RE.sub(_store_fence, source)

    inline_codes: list[str] = []

    def _store_inline(match: re.Match[str]) -> str:
        inline_codes.append(f"<code>{_html.escape(match.group(1))}</code>")
        return inline_tag.format(len(inline_codes) - 1)

    stripped = _INLINE_CODE_RE.sub(_store_inline, stripped)

    # Phase 24 — convert pipe-Markdown tables into fixed-width
    # ``<pre>`` blocks so Telegram aligns columns. Stash each
    # rendered block under a placeholder so the rest of the
    # pipeline (CJK / LaTeX / html.escape / inline-md) doesn't
    # touch the inner text. Restore at the very end alongside
    # fences.
    table_blocks: list[str] = []
    _table_tag = f"\x00TABLE_{nonce}_{{}}\x00"

    def _stash_tables(src: str) -> str:
        if "|" not in src:
            return src
        rendered = pipe_tables_to_pre(src)
        if rendered == src:
            return src
        # Replace each ``<pre>...</pre>`` block produced by
        # pipe_tables_to_pre with a placeholder. Tables are the
        # only producer of <pre> at this stage (fences were
        # already extracted), so we can safely match the tag.
        out: list[str] = []
        idx = 0
        while True:
            start = rendered.find("<pre>", idx)
            if start == -1:
                out.append(rendered[idx:])
                break
            out.append(rendered[idx:start])
            end = rendered.find("</pre>", start)
            if end == -1:
                out.append(rendered[start:])
                break
            block = rendered[start:end + len("</pre>")]
            table_blocks.append(block)
            out.append(_table_tag.format(len(table_blocks) - 1))
            idx = end + len("</pre>")
        return "".join(out)

    stripped = _stash_tables(stripped)

    # CJK leakage repair: abliterated Qwen models occasionally splice
    # Chinese particles (前者 / 后者 / 因此) into Russian/English prose.
    # Translate the common ones and strip unmapped runs. Runs after
    # code extraction (Chinese inside a code block stays raw — it may
    # be intentional) and before LaTeX / html.escape so the cleaned
    # text flows through the rest of the pipeline like ordinary prose.
    stripped = filter_cjk_leakage(stripped)

    # LaTeX → Unicode plain-text. Runs *after* code extraction (math
    # inside a code block stays raw) and *before* html.escape (the
    # Unicode output flows through the same escaping the rest of the
    # prose gets).
    stripped = render_latex_in_text(stripped)

    escaped = _html.escape(stripped)

    escaped = _HR_RE.sub("", escaped)

    def _repl_link(match: re.Match[str]) -> str:
        label = match.group(1)
        href = match.group(2)
        # ``href`` came through html.escape already, so ``&`` is
        # already ``&amp;`` — which is what Telegram expects in an
        # ``href`` attribute.
        return f'<a href="{href}">{label}</a>'

    escaped = _LINK_RE.sub(_repl_link, escaped)
    escaped = _BOLD_RE.sub(r"<b>\1</b>", escaped)
    escaped = _ITALIC_STAR_RE.sub(r"<i>\1</i>", escaped)
    escaped = _ITALIC_UNDER_RE.sub(r"<i>\1</i>", escaped)
    escaped = _STRIKE_RE.sub(r"<s>\1</s>", escaped)
    escaped = _HEADING_RE.sub(r"<b>\1</b>", escaped)

    # 2026-04-26 fix: restore tables BEFORE inline-code. Inline-code
    # placeholders that happen to live inside a pipe-table cell get
    # stashed *together with* the table (the TABLE_ placeholder
    # masks them), so an inline pass first finds nothing to replace
    # in those positions. By the time we restore the table, the
    # inline-pass is already over, leaving raw `\x00INLINE_xxx_N\x00`
    # placeholders inside <pre> — Telegram silently drops the null
    # sentinels and the user sees a literal `INLINE_xxx_0` token.
    # Restore tables first so subsequent inline-pass can also reach
    # their interiors.
    for idx, block in enumerate(table_blocks):
        escaped = escaped.replace(_table_tag.format(idx), block)
    for idx, block in enumerate(inline_codes):
        escaped = escaped.replace(inline_tag.format(idx), block)
    for idx, block in enumerate(code_blocks):
        escaped = escaped.replace(fence_tag.format(idx), block)

    return escaped


async def safe_send_html(
    send_fn: Any,
    text: str,
    *,
    convert: bool = True,
) -> None:
    """Send *text* via ``send_fn`` preferring HTML, falling back to plain.

    ``send_fn`` is any awaitable that accepts ``(text, parse_mode=...)``
    — e.g. ``message.answer`` or ``msg.edit_text``. The first attempt
    runs the converter (unless the caller has already pre-rendered HTML
    and passes ``convert=False``) and uses ``parse_mode="HTML"``. On
    any exception we retry once with the raw ``text`` and
    ``parse_mode=None`` — so a single malformed tag can't swallow
    the reply.
    """
    rendered = markdown_to_telegram_html(text) if convert else text
    try:
        await send_fn(rendered, parse_mode="HTML")
        return
    except Exception as html_exc:
        try:
            await send_fn(text, parse_mode=None)
        except Exception as plain_exc:
            # Both HTML and plain-text paths failed — usually the
            # message/chat was deleted or the bot was kicked. Observable
            # from logs so we don't silently drop user replies.
            log.warning(
                "telegram.safe_send_html.dropped",
                html_error=str(html_exc),
                plain_error=str(plain_exc),
                text_len=len(text),
            )


__all__ = ["markdown_to_telegram_html", "safe_send_html"]
