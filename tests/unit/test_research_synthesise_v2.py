"""Unit tests for kycai.research.synthesise_v2 — the source-locked
report synthesiser. Two layers covered here:

  * ``strip_unbacked_citations`` — the pure post-validator that
    removes citations to URLs not in the allowed set.
  * ``collect_cards_from_materials`` — round-trip through the
    materials dict shape the orchestrator stores per-step.

End-to-end LLM invocation is mocked at ``handle_streaming`` so we can
verify the orchestration without real network.
"""

from __future__ import annotations

from typing import Any, AsyncGenerator

import pytest

from kycai.research import models as M
from kycai.research import synthesise_v2 as SV
from kycai.research.cards import ClaimCard


# ── renumber_citations_and_build_sources (P1) ────────────────────────────────


def _card(idx: int) -> ClaimCard:
    return ClaimCard(
        claim=f"Claim {idx} about something significant in this topic.",
        kind="factual",
        confidence="high",
        source_url=f"https://x.test/{idx}",
    )


def test_renumber_simple_first_cited_becomes_one() -> None:
    cards = [_card(1), _card(2), _card(3)]
    body = "Foo [c2]. Bar [c1]. Baz [c3]."
    out, n, dropped = SV.renumber_citations_and_build_sources(body, cards)
    assert "Foo [1]" in out
    assert "Bar [2]" in out
    assert "Baz [3]" in out
    assert n == 3
    assert dropped == []
    assert "## Источники" in out
    # Order in Источники mirrors first-appearance order — list now
    # uses plain `1. url` numbering, not `[1] url`.
    src_block = out.split("## Источники", 1)[1]
    assert src_block.find("1.") < src_block.find("2.") < src_block.find("3.")
    assert "x.test/2" in src_block.split("1.")[1].split("2.")[0]


def test_renumber_repeat_citation_uses_same_number() -> None:
    cards = [_card(1), _card(2)]
    body = "A [c2]. B [c1]. C [c2]."
    out, n, _ = SV.renumber_citations_and_build_sources(body, cards)
    assert n == 2
    # Body retains [1]/[2] inline citations; source list uses `1.`/`2.`.
    assert out.count("[1]") == 2  # A and C in the body
    assert out.count("[2]") == 1  # B in the body
    src_block = out.split("## Источники", 1)[1]
    assert "1." in src_block and "2." in src_block


def test_renumber_drops_out_of_range() -> None:
    cards = [_card(1)]
    body = "Real [c1]. Forged [c99]."
    out, n, dropped = SV.renumber_citations_and_build_sources(body, cards)
    assert "[c99]" not in out
    assert n == 1
    assert "[c99]" in dropped


def test_renumber_chained_citations() -> None:
    cards = [_card(1), _card(2), _card(3)]
    body = "Multi-source claim [c2][c3][c1]."
    out, n, _ = SV.renumber_citations_and_build_sources(body, cards)
    assert "[1][2][3]" in out
    assert n == 3


def test_renumber_strips_existing_sources_section() -> None:
    cards = [_card(1)]
    body = "Body [c1].\n\n## Источники\n\n[1] https://wrong.test — old"
    out, _, _ = SV.renumber_citations_and_build_sources(body, cards)
    assert "wrong.test" not in out
    assert "x.test/1" in out


def test_renumber_no_citations_no_sources_block() -> None:
    cards = [_card(1)]
    body = "No citations here at all, just prose."
    out, n, _ = SV.renumber_citations_and_build_sources(body, cards)
    assert n == 0
    assert "## Источники" not in out


def test_renumber_converts_legacy_md_link_to_card_ref() -> None:
    """Defensive: model partially complies, mixes [text](url) and
    [cN]. If the URL matches a card, we convert it to [cN]; if it
    doesn't, we strip the link, keep anchor."""
    cards = [_card(7)]
    body = (
        "Per [Wiki](https://x.test/7), Kant lived. Bad: [Forge](https://invented.test/x)."
    )
    out, n, _ = SV.renumber_citations_and_build_sources(body, cards)
    assert n == 1
    assert "Wiki [1]" in out
    assert "invented.test" not in out
    assert "Forge" in out  # anchor preserved


# ── strip_unbacked_citations (legacy) ────────────────────────────────────────


def test_strip_keeps_allowed_url() -> None:
    md = "Kant lived [in Königsberg](https://en.wikipedia.org/wiki/Kant)."
    out, dropped = SV.strip_unbacked_citations(
        md, allowed_urls={"https://en.wikipedia.org/wiki/Kant"}
    )
    assert "https://en.wikipedia.org/wiki/Kant" in out
    assert dropped == []


def test_strip_replaces_disallowed_url_with_anchor_text() -> None:
    md = "Kant wrote [the Critique](https://invented.test/forgery) in 1781."
    out, dropped = SV.strip_unbacked_citations(
        md, allowed_urls={"https://en.wikipedia.org/wiki/Kant"}
    )
    assert "invented.test" not in out
    assert "the Critique" in out
    assert dropped == ["https://invented.test/forgery"]


def test_strip_normalises_trailing_slash() -> None:
    md = "ref [w](https://example.org/page/)"
    out, dropped = SV.strip_unbacked_citations(
        md, allowed_urls={"https://example.org/page"}
    )
    assert "example.org/page" in out  # link kept
    assert dropped == []


def test_strip_handles_multiple_citations_mixed() -> None:
    md = (
        "Per [Wiki](https://en.wikipedia.org/wiki/Kant) and "
        "[Forge](https://thothub.org/x), Kant lectured."
    )
    out, dropped = SV.strip_unbacked_citations(
        md, allowed_urls={"https://en.wikipedia.org/wiki/Kant"}
    )
    assert "Wiki" in out
    assert "Forge" in out
    assert "thothub.org" not in out
    assert dropped == ["https://thothub.org/x"]


# ── collect_cards_from_materials ─────────────────────────────────────────────


def test_collect_cards_from_dict_round_trip() -> None:
    raw_card = {
        "claim": "A long-enough valid claim about Kant.",
        "kind": "factual",
        "confidence": "high",
        "source_url": "https://x.test/a",
        "quote": None,
        "contradicts": [],
        "entities": [],
    }
    materials = [
        {"step_idx": 1, "title": "S1", "cards": [raw_card]},
        {"step_idx": 2, "title": "S2", "cards": []},
    ]
    cards = SV.collect_cards_from_materials(materials)
    assert len(cards) == 1
    assert isinstance(cards[0], ClaimCard)


def test_collect_cards_skips_invalid_dicts() -> None:
    materials = [{"step_idx": 1, "title": "S", "cards": [{"claim": "x"}]}]
    cards = SV.collect_cards_from_materials(materials)
    assert cards == []  # malformed dropped, doesn't crash


def test_collect_cards_keeps_already_typed() -> None:
    c = ClaimCard(
        claim="A long-enough valid claim about Kant.",
        kind="factual",
        confidence="high",
        source_url="https://x.test/a",
    )
    materials = [{"cards": [c]}]
    cards = SV.collect_cards_from_materials(materials)
    assert cards == [c]


# ── synthesise_report_v2 ────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_synthesise_v2_returns_empty_when_no_cards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s = M.ResearchSessionState(session_id="s", tid=1, question="q")
    md, dropped = await SV.synthesise_report_v2(
        session=s,
        materials=[{"step_idx": 1, "cards": []}],
        user_id="tg:1",
        api_key=None,
    )
    assert md == ""
    assert dropped == []


@pytest.mark.asyncio
async def test_synthesise_v2_renumbers_citations_and_builds_sources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Phase 4 (P1) — model writes [c2] / [c1] / [c2] in body; the
    post-processor renumbers in order of first appearance and emits
    a fresh ``## Источники`` section."""
    s = M.ResearchSessionState(session_id="s", tid=1, question="q")
    s.plan = [M.PlanStep(title="t", description="d")]
    s.target_pages = 5
    materials = [
        {
            "step_idx": 1,
            "cards": [
                {
                    "claim": "First claim about Kant's lectures.",
                    "kind": "factual",
                    "confidence": "high",
                    "source_url": "https://en.wikipedia.org/wiki/Kant",
                },
                {
                    "claim": "Second claim about Königsberg.",
                    "kind": "factual",
                    "confidence": "medium",
                    "source_url": "https://plato.stanford.edu/entries/kant",
                },
            ],
        }
    ]
    streamed_md = (
        "Kant lectured at Königsberg [c2]. Earlier he had been a "
        "private tutor [c1]. He returned to lecturing [c2] after."
    )

    async def fake_stream(
        user_text: str, role: str, *, history=None, api_key=None, user_id=None
    ) -> AsyncGenerator[str, None]:
        yield streamed_md

    monkeypatch.setattr(SV, "handle_streaming", fake_stream)

    md, dropped = await SV.synthesise_report_v2(
        session=s,
        materials=materials,
        user_id="tg:1",
        api_key=None,
    )
    # First-cited card (c2 = stanford) becomes [1]; c1 = wiki becomes [2]
    assert "[1]" in md
    assert "[2]" in md
    assert "[c1]" not in md
    assert "[c2]" not in md
    assert "## Источники" in md
    assert "plato.stanford.edu" in md
    assert "wikipedia.org/wiki/Kant" in md
    assert dropped == []


def test_renumber_dedupes_cards_with_same_url() -> None:
    """User report 2026-04-28: same source url appeared 2-3× in the
    bibliography because each card got its own slot. Now we dedupe
    by normalised URL — citations to two different cards that share
    a URL collapse to the same [N] number, and the bibliography
    lists that URL once."""
    cards = [
        ClaimCard(
            claim="First claim from page A.",
            kind="factual", confidence="high",
            source_url="https://a.test/page",
        ),
        ClaimCard(
            claim="Second claim from same page A.",
            kind="factual", confidence="high",
            source_url="https://a.test/page",
        ),
        ClaimCard(
            claim="Claim from a different page B.",
            kind="factual", confidence="high",
            source_url="https://b.test/page",
        ),
    ]
    body = "Foo [c1]. Bar [c2]. Baz [c3]."
    out, n, _ = SV.renumber_citations_and_build_sources(body, cards)
    # Two cards share URL → both citations resolve to [1]; third
    # card on a different URL becomes [2].
    assert "Foo [1]" in out
    assert "Bar [1]" in out
    assert "Baz [2]" in out
    assert n == 2
    src_block = out.split("## Источники", 1)[1]
    # a.test appears once, b.test once.
    assert src_block.count("a.test/page") == 1
    assert src_block.count("b.test/page") == 1


def test_renumber_dedupes_in_gost_mode() -> None:
    cards = [
        ClaimCard(
            claim="A first claim that is reasonably long.",
            kind="factual", confidence="high",
            source_url="https://a.test/x",
        ),
        ClaimCard(
            claim="A second claim from the same URL.",
            kind="factual", confidence="high",
            source_url="https://A.test/X/",  # case + slash variant
        ),
    ]
    out, n, _ = SV.renumber_citations_and_build_sources(
        "Body [c1] more [c2].", cards,
        url_to_title={"https://a.test/x": "Page Title"},
        gost=True, today_iso="28.04.2026",
    )
    assert n == 1
    assert "Body [1]" in out
    assert "more [1]" in out
    src_block = out.split("## Список использованных источников", 1)[1]
    assert src_block.count("a.test/x") == 1


def test_renumber_gost_section_header_and_entry_format() -> None:
    """ГОСТ-mode renders «## Список использованных источников» and
    formats each entry per ГОСТ Р 7.0.100-2018 / 7.82-2001 short form
    for electronic resources."""
    cards = [_card(1), _card(2)]
    body = "Body [c2]. More [c1]."
    url_to_title = {
        "https://x.test/1": "Page One Title",
        "https://x.test/2": "Page Two Title",
    }
    out, n, _ = SV.renumber_citations_and_build_sources(
        body, cards, url_to_title=url_to_title, gost=True,
        today_iso="28.04.2026",
    )
    assert n == 2
    assert "## Список использованных источников" in out
    # Plain Источники heading must NOT appear in ГОСТ mode.
    assert "## Источники" not in out
    # First-cited (c2) becomes entry 1 with its title.
    assert "1. Page Two Title. — Текст : электронный // URL : https://x.test/2 (дата обращения: 28.04.2026)." in out
    assert "2. Page One Title. — Текст : электронный // URL : https://x.test/1 (дата обращения: 28.04.2026)." in out


def test_renumber_gost_falls_back_to_claim_when_no_title() -> None:
    """When the URL→title map doesn't have a hit, the ГОСТ entry
    falls back to the card's claim text (truncated to 220 chars)."""
    cards = [_card(7)]
    body = "Foo [c1]."
    out, _, _ = SV.renumber_citations_and_build_sources(
        body, cards, url_to_title={}, gost=True, today_iso="28.04.2026",
    )
    # Claim text used as «Название» since no title available.
    assert "Claim 7 about something significant in this topic" in out
    assert "URL : https://x.test/7" in out


def test_render_title_page_uppercases_institution_and_work_type() -> None:
    meta = {
        "work_type": "курсовая работа",
        "institution": "московский государственный университет",
        "department": "Кафедра философии",
        "author": "Иванов И. И.",
        "supervisor": "проф. Петров П. П.",
        "city": "Москва",
        "year": "2026",
        "topic_full": "Кант и Кёнигсберг",
        "udk": "1(091)",
    }
    page = SV._render_title_page(meta)
    assert "МОСКОВСКИЙ ГОСУДАРСТВЕННЫЙ УНИВЕРСИТЕТ" in page
    assert "**КУРСОВАЯ РАБОТА**" in page
    assert "«Кант и Кёнигсберг»" in page
    assert "УДК 1(091)" in page
    assert "Иванов И. И." in page
    assert "Москва — 2026" in page


def test_render_title_page_uses_placeholders_for_missing() -> None:
    meta = {"work_type": "реферат"}
    page = SV._render_title_page(meta)
    assert "**РЕФЕРАТ**" in page
    # Author / supervisor / topic are blank → placeholder
    assert "__________" in page
