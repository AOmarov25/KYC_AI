"""Unit tests for kycai.research.cards — ClaimCard dataclass,
schema builder, and the post-extraction validators that defend against
the "model invented a quote" / "model invented a URL" failure modes.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from kycai.research import cards as C


# ── ClaimCard model ──────────────────────────────────────────────────────────


def test_claim_card_minimal_valid() -> None:
    c = C.ClaimCard(
        claim="Kant lectured at Königsberg from 1755 onwards.",
        kind="factual",
        confidence="high",
        source_url="https://en.wikipedia.org/wiki/Kant",
    )
    assert c.kind == "factual"
    assert c.contradicts == []
    assert c.entities == []
    assert c.quote is None


def test_claim_card_rejects_too_short_claim() -> None:
    with pytest.raises(ValidationError):
        C.ClaimCard(
            claim="x",
            kind="factual",
            confidence="high",
            source_url="https://x.test/a",
        )


def test_claim_card_rejects_unknown_kind() -> None:
    with pytest.raises(ValidationError):
        C.ClaimCard(
            claim="Long enough claim to pass minimum length.",
            kind="speculative",  # type: ignore[arg-type]
            confidence="high",
            source_url="https://x.test/a",
        )


def test_claim_card_rejects_unknown_confidence() -> None:
    with pytest.raises(ValidationError):
        C.ClaimCard(
            claim="Long enough claim to pass minimum length.",
            kind="factual",
            confidence="certain",  # type: ignore[arg-type]
            source_url="https://x.test/a",
        )


# ── schema builder ───────────────────────────────────────────────────────────


def test_schema_builder_well_formed() -> None:
    s = C.build_claim_extraction_schema()
    assert s["type"] == "object"
    items = s["properties"]["claims"]["items"]
    assert items["properties"]["kind"]["enum"] == [
        "factual", "interpretive", "quote", "contested",
    ]
    assert items["properties"]["confidence"]["enum"] == [
        "high", "medium", "low",
    ]
    assert items["required"] == [
        "claim", "kind", "confidence", "source_url",
    ]


# ── quote_in_source ──────────────────────────────────────────────────────────


def test_quote_in_source_exact_match_passes() -> None:
    src = "Kant lectured at the University of Königsberg from 1755."
    assert C.quote_in_source("Kant lectured at the University", src)


def test_quote_in_source_whitespace_tolerant() -> None:
    src = "Kant\nlectured\nat\nKönigsberg."
    assert C.quote_in_source("Kant lectured at Königsberg", src)


def test_quote_in_source_case_tolerant() -> None:
    src = "KANT LECTURED AT KÖNIGSBERG"
    assert C.quote_in_source("kant lectured at königsberg", src)


def test_quote_in_source_rejects_paraphrase() -> None:
    src = "Kant lectured at Königsberg University starting in 1755."
    # Reordered + paraphrased — should NOT match
    assert not C.quote_in_source(
        "Kant began lectures at the Albertina in 1755", src
    )


def test_quote_in_source_rejects_too_short_quote() -> None:
    src = "anything that follows here"
    # 3-char quote is below the meaningful threshold
    assert not C.quote_in_source("any", src)


# ── drop_unbacked_quotes ─────────────────────────────────────────────────────


def test_drop_unbacked_quotes_keeps_clean_card() -> None:
    src = (
        "Immanuel Kant was a German philosopher from Königsberg. "
        "He lectured for over 40 years at the Albertina."
    )
    url = "https://en.wikipedia.org/wiki/Immanuel_Kant"
    cards = [
        C.ClaimCard(
            claim="Kant was a German philosopher from Königsberg.",
            kind="factual",
            confidence="high",
            source_url=url,
            quote="Immanuel Kant was a German philosopher from Königsberg.",
        )
    ]
    kept, reasons = C.drop_unbacked_quotes(
        cards, expected_url=url, source_content=src
    )
    assert len(kept) == 1
    assert reasons == []


def test_drop_unbacked_quotes_rejects_url_mismatch() -> None:
    src = "anything"
    url = "https://x.test/a"
    cards = [
        C.ClaimCard(
            claim="A long-enough claim about something.",
            kind="factual",
            confidence="medium",
            source_url="https://x.test/different",  # invented
            quote=None,
        )
    ]
    kept, reasons = C.drop_unbacked_quotes(
        cards, expected_url=url, source_content=src
    )
    assert kept == []
    assert any("url_mismatch" in r for r in reasons)


def test_drop_unbacked_quotes_rejects_invented_quote() -> None:
    src = "Kant lectured at Königsberg."
    url = "https://x.test/a"
    cards = [
        C.ClaimCard(
            claim="Some claim about the philosopher.",
            kind="factual",
            confidence="high",
            source_url=url,
            # this quote does NOT appear in src
            quote="Kant wrote the Critique of Pure Reason in 1781.",
        )
    ]
    kept, reasons = C.drop_unbacked_quotes(
        cards, expected_url=url, source_content=src
    )
    assert kept == []
    assert any("quote_not_in_source" in r for r in reasons)


def test_drop_unbacked_quotes_keeps_card_with_no_quote() -> None:
    """quote=None means "summary-only card" — kept regardless of source."""
    src = "any content here"
    url = "https://x.test/a"
    cards = [
        C.ClaimCard(
            claim="Summary-style claim with no verbatim quote.",
            kind="interpretive",
            confidence="medium",
            source_url=url,
            quote=None,
        )
    ]
    kept, reasons = C.drop_unbacked_quotes(
        cards, expected_url=url, source_content=src
    )
    assert len(kept) == 1


def test_drop_unbacked_quotes_url_normalisation_trailing_slash() -> None:
    src = "Kant lectured."
    url = "https://x.test/a"
    cards = [
        C.ClaimCard(
            claim="A long claim about Kant lecturing somewhere.",
            kind="factual",
            confidence="medium",
            source_url="https://x.test/a/",  # trailing slash
            quote="Kant lectured.",
        )
    ]
    kept, _ = C.drop_unbacked_quotes(
        cards, expected_url=url, source_content=src
    )
    assert len(kept) == 1  # accepted despite slash difference
