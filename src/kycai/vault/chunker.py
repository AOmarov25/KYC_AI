"""Markdown-aware chunker for Obsidian vault RAG — Phase 8B.

Splits a note body into chunks whose boundaries respect markdown structure:

1. Headings first — each section keeps the heading stack as metadata, so a
   retrieved chunk can cite "Top > Sub > Deep".
2. Paragraphs second — inside a section, paragraphs (blank-line-separated)
   are accumulated until the token target is reached.
3. Hard token split as a last resort — only fires when a single paragraph
   exceeds ``MAX_CHUNK_TOKENS_HARD`` on its own.

Chunk overlap is paragraph-granular on the normal path (tail paragraphs
carry into the next chunk up to ``OVERLAP_TOKENS``) and token-granular on
the hard-split path. This keeps semantic continuity for retrieval without
duplicating whole sections.

If ``tiktoken`` is unavailable (e.g. stripped test environment) we fall
back to a word-count × 1.3 approximation — good enough for tests; the
container image has tiktoken available for production.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

try:
    import tiktoken

    _TOKENIZER = tiktoken.get_encoding("cl100k_base")

    def count_tokens(text: str) -> int:
        return len(_TOKENIZER.encode(text))

except ImportError:  # pragma: no cover — exercised only when tiktoken missing
    _TOKENIZER = None  # type: ignore[assignment]

    def count_tokens(text: str) -> int:
        return int(len(text.split()) * 1.3)


TARGET_CHUNK_TOKENS = 900
OVERLAP_TOKENS = 120
MAX_CHUNK_TOKENS_HARD = 1200


@dataclass
class Chunk:
    """A markdown-aware chunk of a note."""

    content: str
    chunk_index: int
    heading_path: list[str] = field(default_factory=list)
    token_count: int = 0

    def source_id(self, note_id: str, revision: int) -> str:
        """Format: ``note:{uuid}:rev:{n}:chunk:{i}``."""
        return f"note:{note_id}:rev:{revision}:chunk:{self.chunk_index}"


_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")


def _pre_clean(body: str) -> str:
    body = body.replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in body.split("\n")]
    return "\n".join(lines).strip()


def _split_by_headings(body: str) -> list[tuple[list[str], str]]:
    """Split body by ATX headings; each section carries its ancestor stack."""
    lines = body.split("\n")
    sections: list[tuple[list[str], list[str]]] = []
    heading_stack: list[tuple[int, str]] = []  # (level, title)
    current_lines: list[str] = []

    def flush() -> None:
        path = [t for _, t in heading_stack]
        sections.append((path, list(current_lines)))

    for line in lines:
        m = _HEADING_RE.match(line)
        if m:
            flush()
            current_lines.clear()
            level = len(m.group(1))
            title = m.group(2)
            while heading_stack and heading_stack[-1][0] >= level:
                heading_stack.pop()
            heading_stack.append((level, title))
        else:
            current_lines.append(line)

    flush()

    out: list[tuple[list[str], str]] = []
    for path, raw_lines in sections:
        body_text = "\n".join(raw_lines).strip()
        if not body_text and not path:
            # Pre-heading empty preamble — skip.
            continue
        out.append((path, body_text))
    return out


def _split_by_paragraphs(text: str) -> list[str]:
    paragraphs = re.split(r"\n\s*\n", text)
    return [p.strip() for p in paragraphs if p.strip()]


def _split_by_tokens(text: str, target: int, overlap: int) -> list[str]:
    """Hard-split a very long block with token-level overlap."""
    if _TOKENIZER is None:  # pragma: no cover — fallback path
        char_per_token = 4
        chunk_chars = target * char_per_token
        overlap_chars = overlap * char_per_token
        out: list[str] = []
        i = 0
        step = max(chunk_chars - overlap_chars, 1)
        while i < len(text):
            end = min(i + chunk_chars, len(text))
            out.append(text[i:end])
            if end == len(text):
                break
            i += step
        return out

    tokens = _TOKENIZER.encode(text)
    out = []
    i = 0
    step = max(target - overlap, 1)
    while i < len(tokens):
        end = min(i + target, len(tokens))
        out.append(_TOKENIZER.decode(tokens[i:end]))
        if end == len(tokens):
            break
        i += step
    return out


def chunk_markdown(body: str) -> list[Chunk]:
    """Split *body* into chunks, preserving heading hierarchy.

    Strategy:
    1. Pre-clean (normalize line endings, trim).
    2. Split by headings first (preserves semantic boundaries).
    3. Within each section, pack paragraphs up to ``TARGET_CHUNK_TOKENS``.
    4. If a paragraph > ``MAX_CHUNK_TOKENS_HARD``, hard-split by tokens.
    5. Attach ``heading_path`` to every chunk.
    """
    body = _pre_clean(body)
    if not body:
        return []

    sections = _split_by_headings(body)
    chunks: list[Chunk] = []
    state = {"idx": 0}  # mutable counter for nested closure

    for heading_path, section_body in sections:
        if not section_body:
            continue

        section_tokens = count_tokens(section_body)
        if section_tokens <= TARGET_CHUNK_TOKENS:
            chunks.append(
                Chunk(
                    content=section_body,
                    chunk_index=state["idx"],
                    heading_path=list(heading_path),
                    token_count=section_tokens,
                )
            )
            state["idx"] += 1
            continue

        paragraphs = _split_by_paragraphs(section_body)
        buf: list[str] = []
        buf_tokens = 0

        def flush_buf() -> None:
            nonlocal buf, buf_tokens
            if not buf:
                return
            text = "\n\n".join(buf)
            chunks.append(
                Chunk(
                    content=text,
                    chunk_index=state["idx"],
                    heading_path=list(heading_path),
                    token_count=buf_tokens,
                )
            )
            state["idx"] += 1
            # Tail overlap: keep last paragraphs up to OVERLAP_TOKENS.
            overlap_acc: list[str] = []
            overlap_tok = 0
            for p in reversed(buf):
                p_tok = count_tokens(p)
                if overlap_tok + p_tok > OVERLAP_TOKENS and overlap_acc:
                    break
                overlap_acc.insert(0, p)
                overlap_tok += p_tok
                if overlap_tok >= OVERLAP_TOKENS:
                    break
            buf = list(overlap_acc)
            buf_tokens = overlap_tok

        for para in paragraphs:
            para_tokens = count_tokens(para)

            if para_tokens > MAX_CHUNK_TOKENS_HARD:
                flush_buf()
                for hs in _split_by_tokens(
                    para, TARGET_CHUNK_TOKENS, OVERLAP_TOKENS
                ):
                    chunks.append(
                        Chunk(
                            content=hs,
                            chunk_index=state["idx"],
                            heading_path=list(heading_path),
                            token_count=count_tokens(hs),
                        )
                    )
                    state["idx"] += 1
                continue

            if buf_tokens + para_tokens > TARGET_CHUNK_TOKENS and buf:
                flush_buf()

            buf.append(para)
            buf_tokens += para_tokens

        flush_buf()

    return chunks


__all__ = [
    "Chunk",
    "MAX_CHUNK_TOKENS_HARD",
    "OVERLAP_TOKENS",
    "TARGET_CHUNK_TOKENS",
    "chunk_markdown",
    "count_tokens",
]
