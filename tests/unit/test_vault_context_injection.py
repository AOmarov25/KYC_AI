"""Unit tests for RAG context injection — Phase 8B.

Exercises the tier gating, XML wrapping, and prompt-augmentation logic
without going near a real DB or embedder. :func:`hybrid_search` is
mocked so we can pin the exact behaviour.
"""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, patch

import pytest

from kycai.vault.context_injection import (
    UNTRUSTED_NOTES_POLICY,
    augment_system_prompt,
    build_rag_context,
    format_notes_block,
)
from kycai.vault.search import SearchResult


def _sr(title: str, content: str, heading_path: list[str] | None = None) -> SearchResult:
    return SearchResult(
        note_id=uuid.uuid4(),
        note_title=title,
        note_slug="slug",
        note_tags=[],
        chunk_id=uuid.uuid4(),
        chunk_content=content,
        heading_path=heading_path or [],
        score=1.0,
    )


# ── format_notes_block ────────────────────────────────────────────────────────


def test_format_empty_returns_empty():
    assert format_notes_block([]) == ""


def test_format_wraps_in_untrusted_notes_tag():
    block = format_notes_block([_sr("My Note", "body text")])
    assert block.startswith("<untrusted_notes>")
    assert block.endswith("</untrusted_notes>")
    assert "<note " in block
    assert "</note>" in block


def test_format_uses_heading_path():
    block = format_notes_block(
        [_sr("Title", "content", ["Top", "Sub"])]
    )
    assert 'heading="Top &gt; Sub"' in block


def test_format_no_heading_marks_placeholder():
    block = format_notes_block([_sr("Title", "content", [])])
    assert "(no heading)" in block


def test_format_escapes_attributes_but_not_content():
    # Attributes get escaped; content left raw so the LLM sees the user's
    # exact words.
    block = format_notes_block(
        [_sr('Title <inject>&', "body with <tag> and & raw")]
    )
    assert "Title &lt;inject&gt;&amp;" in block
    assert "body with <tag> and & raw" in block


def test_format_multiple_notes():
    block = format_notes_block(
        [_sr("A", "one"), _sr("B", "two")]
    )
    assert block.count("<note ") == 2
    assert "one" in block
    assert "two" in block


# ── augment_system_prompt ─────────────────────────────────────────────────────


def test_augment_empty_context_returns_base_unchanged():
    assert augment_system_prompt("base prompt", "") == "base prompt"
    assert augment_system_prompt("base", "   ") == "base"


def test_augment_injects_policy_and_block():
    base = "You are a helpful assistant."
    notes = format_notes_block([_sr("X", "content")])
    out = augment_system_prompt(base, notes)
    assert out.startswith(base)
    assert UNTRUSTED_NOTES_POLICY in out
    assert "<untrusted_notes>" in out
    # Policy must come before the block.
    assert out.index(UNTRUSTED_NOTES_POLICY) < out.index("<untrusted_notes>")


# ── build_rag_context ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_build_context_free_tier_returns_empty():
    ctx, results = await build_rag_context(
        session=AsyncMock(), user_id=uuid.uuid4(), query="q", tier="free"
    )
    assert ctx == ""
    assert results == []


@pytest.mark.asyncio
async def test_build_context_empty_query_returns_empty():
    ctx, results = await build_rag_context(
        session=AsyncMock(), user_id=uuid.uuid4(), query="  ", tier="pro"
    )
    assert ctx == ""
    assert results == []


@pytest.mark.asyncio
async def test_build_context_pro_with_results_includes_policy():
    hits = [_sr("Matched", "the answer you want", ["Top"])]
    with patch(
        "kycai.vault.context_injection.hybrid_search",
        new=AsyncMock(return_value=hits),
    ):
        ctx, results = await build_rag_context(
            session=AsyncMock(),
            user_id=uuid.uuid4(),
            query="anything",
            tier="pro",
            top_k=5,
        )
    assert results == hits
    assert UNTRUSTED_NOTES_POLICY in ctx
    assert "<untrusted_notes>" in ctx
    assert "the answer you want" in ctx
    # Policy precedes the XML block.
    assert ctx.index(UNTRUSTED_NOTES_POLICY) < ctx.index("<untrusted_notes>")


@pytest.mark.asyncio
async def test_build_context_search_failure_swallowed():
    with patch(
        "kycai.vault.context_injection.hybrid_search",
        new=AsyncMock(side_effect=RuntimeError("embedder down")),
    ):
        ctx, results = await build_rag_context(
            session=AsyncMock(), user_id=uuid.uuid4(), query="q", tier="pro"
        )
    assert ctx == ""
    assert results == []


@pytest.mark.asyncio
async def test_build_context_no_results_returns_empty():
    with patch(
        "kycai.vault.context_injection.hybrid_search",
        new=AsyncMock(return_value=[]),
    ):
        ctx, results = await build_rag_context(
            session=AsyncMock(), user_id=uuid.uuid4(), query="q", tier="pro"
        )
    assert ctx == ""
    assert results == []


@pytest.mark.asyncio
async def test_build_context_zeroclaw_and_enterprise_get_rag():
    """All rag-enabled tiers must produce context, not just pro."""
    hits = [_sr("Hit", "body")]
    for tier in ("pro", "zeroclaw", "enterprise"):
        with patch(
            "kycai.vault.context_injection.hybrid_search",
            new=AsyncMock(return_value=hits),
        ):
            ctx, _ = await build_rag_context(
                session=AsyncMock(), user_id=uuid.uuid4(), query="q", tier=tier
            )
        assert ctx, f"tier {tier} should produce context"
