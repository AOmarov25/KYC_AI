"""Claim cards — research-deep-overhaul Phase C.

A *claim card* is one atomic factual or interpretive statement that
came from a single fetched source. Every claim that reaches the final
report MUST be backed by at least one card.

The card carries the source URL, a verbatim quote pulled from the
source content, the LLM's confidence in the extraction, and the
entities mentioned. The synthesis pass cites by ``source_url``, which
is structurally enforced — we ban citations to URLs not in the
extracted-cards set, eliminating the "model invents a URL" failure
mode we observed in the Kant smoke run.

This module exposes:

* :class:`ClaimCard` — pydantic model.
* :func:`build_claim_extraction_schema` — JSON Schema for the LLM
  ``response_format=json_schema`` call. xgrammar-validated; same
  decoder backend as ``synthesis_schema.py``.
* :func:`drop_unbacked_quotes` — defensive post-validator. Even with
  schema, the extractor can quote text that's NOT in the source. We
  drop those cards rather than let them propagate.

The module is pure / no I/O — all LLM-calling logic lives in
``research/extract.py``.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Literal

from pydantic import BaseModel, Field

ClaimKind = Literal["factual", "interpretive", "quote", "contested"]
Confidence = Literal["high", "medium", "low"]


class ClaimCard(BaseModel):
    """One atomic claim with its source binding."""

    claim: str = Field(..., min_length=10, max_length=600)
    kind: ClaimKind
    confidence: Confidence
    source_url: str = Field(..., min_length=4)
    quote: str | None = Field(default=None, max_length=1500)
    page_or_section: str | None = Field(default=None, max_length=120)
    contradicts: list[str] = Field(default_factory=list, max_length=8)
    entities: list[str] = Field(default_factory=list, max_length=12)


class ClaimExtraction(BaseModel):
    """Wrapper the schema returns — list[ClaimCard]."""

    claims: list[ClaimCard] = Field(default_factory=list, max_length=20)


# ── JSON schema for vLLM xgrammar response_format ────────────────────────────


def build_claim_extraction_schema() -> dict[str, Any]:
    """Static JSON Schema for one source-extraction call.

    ``source_url`` could in principle be enum-bounded to the single
    URL we passed in (xgrammar would forbid invention), but a single
    enum value confuses some xgrammar versions. We instead validate
    URL identity in :func:`drop_unbacked_quotes` and cap the field
    by length. Quote-substring validation also runs there.
    """
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["claims"],
        "properties": {
            "claims": {
                "type": "array",
                "maxItems": 20,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": [
                        "claim",
                        "kind",
                        "confidence",
                        "source_url",
                    ],
                    "properties": {
                        "claim": {
                            "type": "string",
                            "minLength": 10,
                            "maxLength": 600,
                        },
                        "kind": {
                            "type": "string",
                            "enum": [
                                "factual",
                                "interpretive",
                                "quote",
                                "contested",
                            ],
                        },
                        "confidence": {
                            "type": "string",
                            "enum": ["high", "medium", "low"],
                        },
                        "source_url": {
                            "type": "string",
                            "minLength": 4,
                            "maxLength": 600,
                        },
                        "quote": {
                            "type": ["string", "null"],
                            "maxLength": 1500,
                        },
                        "page_or_section": {
                            "type": ["string", "null"],
                            "maxLength": 120,
                        },
                        "contradicts": {
                            "type": "array",
                            "maxItems": 8,
                            "items": {"type": "string", "maxLength": 300},
                        },
                        "entities": {
                            "type": "array",
                            "maxItems": 12,
                            "items": {"type": "string", "maxLength": 80},
                        },
                    },
                },
            }
        },
    }


# ── post-extraction validators ───────────────────────────────────────────────


def _normalise_for_substring(s: str) -> str:
    """Lower-case, NFKC-normalised, whitespace-collapsed. Used to test
    whether a quote is *substantively* present in a source content
    even when whitespace, case, or punctuation differs slightly."""
    s = unicodedata.normalize("NFKC", s).lower()
    s = re.sub(r"\s+", " ", s).strip()
    return s


def quote_in_source(quote: str, source_content: str) -> bool:
    """True when *quote* appears in *source_content* (whitespace- and
    case-insensitive). Catches the "extractor paraphrased instead of
    quoting" failure mode."""
    if not quote or not source_content:
        return False
    q = _normalise_for_substring(quote)
    if len(q) < 5:
        return False  # too short to be a meaningful quote
    return q in _normalise_for_substring(source_content)


def drop_unbacked_quotes(
    cards: list[ClaimCard],
    *,
    expected_url: str,
    source_content: str,
) -> tuple[list[ClaimCard], list[str]]:
    """Return ``(kept, dropped_reasons)``. A card is dropped when:

    * its ``source_url`` doesn't match the URL we passed to the
      extractor (the model invented a citation), OR
    * its ``quote`` is non-empty but not actually present in the
      source content (the model paraphrased and lied about it).

    Cards with ``quote=None`` are kept — quote is optional. We trade
    a tiny amount of paraphrase risk for keeping pure-summary cards
    on sources that don't lend themselves to verbatim extraction."""
    kept: list[ClaimCard] = []
    reasons: list[str] = []
    norm_expected = _normalise_url(expected_url)
    for c in cards:
        if _normalise_url(c.source_url) != norm_expected:
            reasons.append(
                f"url_mismatch:{c.source_url[:80]}!={expected_url[:80]}"
            )
            continue
        if c.quote and not quote_in_source(c.quote, source_content):
            reasons.append(
                f"quote_not_in_source:{c.quote[:60]}"
            )
            continue
        kept.append(c)
    return kept, reasons


def _normalise_url(url: str) -> str:
    s = (url or "").strip().lower().rstrip("/")
    # tolerate scheme/host casing & trailing slashes
    return s


__all__ = [
    "ClaimCard",
    "ClaimExtraction",
    "ClaimKind",
    "Confidence",
    "build_claim_extraction_schema",
    "drop_unbacked_quotes",
    "quote_in_source",
]
