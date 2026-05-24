"""Adversarial audit pass — research-deep-overhaul Phase D.

After ``synthesise_report_v2`` produces a draft, the audit pass reads
it as a hostile reader: every paragraph must either (a) have a card
backing it, (b) be soft-toned («по доступным источникам…»), or (c) be
removed.

Two-stage:

1. ``audit_report`` — schema-validated LLM call on ``kus-coder``
   (deliberately a different model from the one that wrote the draft;
   non-abliterated FP8). Returns a list of :class:`AuditFinding`
   structurally locked to a 4-action enum
   (``strip / soften / annotate / keep``).
2. ``apply_audit`` — pure string transform that applies the findings
   to the Markdown. Strip removes the paragraph; soften adds a
   hedging prefix and removes specific dates/names; annotate appends
   a footnote.

Failure mode: any exception → return the draft untouched (logged at
WARN). The orchestrator is wired to swallow audit failures so a
flaky audit pass cannot block report delivery.
"""

from __future__ import annotations

import json
import re
import time
from copy import deepcopy
from typing import Any, Literal

import structlog
from pydantic import BaseModel, Field, ValidationError

from kycai.llm.lite_client import _resolve_client
from kycai.llm.sampling import SAMPLING
from kycai.research.cards import ClaimCard

log = structlog.get_logger(__name__)


AuditIssue = Literal[
    "unsupported",
    "overclaim",
    "wrong_attribution",
    "internal_contradiction",
    "ok",
]
AuditFix = Literal["strip", "soften", "annotate", "keep"]


class AuditFinding(BaseModel):
    paragraph_quote: str = Field(..., min_length=10, max_length=600)
    issue: AuditIssue
    supporting_card_url: str | None = Field(default=None, max_length=600)
    suggested_fix: AuditFix
    note: str = Field(default="", max_length=300)


class AuditOutput(BaseModel):
    findings: list[AuditFinding] = Field(default_factory=list, max_length=40)


_SCHEMA_NAME = "kycai_research_audit"


def _build_audit_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["findings"],
        "properties": {
            "findings": {
                "type": "array",
                "maxItems": 40,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": [
                        "paragraph_quote",
                        "issue",
                        "suggested_fix",
                    ],
                    "properties": {
                        "paragraph_quote": {
                            "type": "string",
                            "minLength": 10,
                            "maxLength": 600,
                        },
                        "issue": {
                            "type": "string",
                            "enum": [
                                "unsupported",
                                "overclaim",
                                "wrong_attribution",
                                "internal_contradiction",
                                "ok",
                            ],
                        },
                        "supporting_card_url": {
                            "type": ["string", "null"],
                            "maxLength": 600,
                        },
                        "suggested_fix": {
                            "type": "string",
                            "enum": [
                                "strip",
                                "soften",
                                "annotate",
                                "keep",
                            ],
                        },
                        "note": {
                            "type": "string",
                            "maxLength": 300,
                        },
                    },
                },
            }
        },
    }


_SYSTEM_PROMPT = (
    "You are auditing a deep-research report for unsupported claims. "
    "Read every paragraph and judge whether the CLAIM CARDS list "
    "supports it.\n"
    "\n"
    "Output ONE JSON object {\"findings\": [...]} per the schema. "
    "For each FACTUAL paragraph (skip headers, transitional prose, "
    "and the executive summary) emit one finding:\n"
    "  * paragraph_quote — the FIRST 1-2 SENTENCES of the paragraph "
    "verbatim (so apply_audit can locate it). Do NOT paraphrase.\n"
    "  * issue — unsupported (no card backs it), overclaim (cards "
    "weaker than the claim), wrong_attribution (cited URL doesn't "
    "actually contain this), internal_contradiction (the report "
    "contradicts itself), or ok (cards do back this).\n"
    "  * supporting_card_url — when issue=ok or overclaim/soften, "
    "the URL of the card you would tie it to. null otherwise.\n"
    "  * suggested_fix — strip (delete the paragraph), soften "
    "(prefix «по доступным источникам» and drop specific dates/"
    "names), annotate (mark with [†] footnote), keep (no-op for "
    "ok).\n"
    "  * note — 1-line explanation. Skip filler.\n"
    "\n"
    "BIAS: prefer SOFTEN over STRIP. We trade a slightly mushier "
    "report for one that doesn't lose half its content. Only strip "
    "when the paragraph is obviously fabricated — specific dates "
    "with no card source, fake quotations, etc.\n"
    "\n"
    "Output JSON only."
)


def _tune_kwargs(base_kwargs: dict[str, Any]) -> dict[str, Any]:
    out = deepcopy(base_kwargs)
    extra = out.get("extra_body") or {}
    if not isinstance(extra, dict):
        extra = {}
    chat_kwargs = extra.get("chat_template_kwargs") or {}
    if not isinstance(chat_kwargs, dict):
        chat_kwargs = {}
    chat_kwargs["enable_thinking"] = False
    extra["chat_template_kwargs"] = chat_kwargs
    out["extra_body"] = extra
    return out


def _format_cards_summary(cards: list[ClaimCard]) -> str:
    """Compact card list for the audit prompt — URL + claim only.
    Quotes/contradicts dropped to keep prompt size bounded."""
    lines: list[str] = []
    for i, c in enumerate(cards, start=1):
        lines.append(
            f"[{i}] {c.source_url}\n    {c.claim}"
        )
    return "\n".join(lines) if lines else "(no cards)"


async def audit_report(
    *,
    report_md: str,
    cards: list[ClaimCard],
    user_id: str,
    api_key: str | None,
    max_tokens: int | None = None,
) -> list[AuditFinding]:
    """Run the audit. Returns ``[]`` on any failure mode."""
    started = time.monotonic()
    if not report_md.strip() or not cards:
        return []
    base_kwargs = SAMPLING.research_skeptic.to_openai_kwargs()
    kwargs = _tune_kwargs(base_kwargs)
    if max_tokens is not None:
        kwargs["max_tokens"] = max_tokens
    schema = _build_audit_schema()
    kwargs["response_format"] = {
        "type": "json_schema",
        "json_schema": {
            "name": _SCHEMA_NAME,
            "schema": schema,
            "strict": True,
        },
    }
    kwargs["tool_choice"] = "none"

    user_payload = (
        f"CLAIM CARDS (your only ground truth):\n"
        f"{_format_cards_summary(cards)}\n\n"
        f"REPORT TO AUDIT:\n---BEGIN---\n{report_md}\n---END---"
    )
    messages = [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {"role": "user", "content": user_payload},
    ]

    try:
        client, _ = _resolve_client(api_key)
        resp = await client.chat.completions.create(
            messages=messages, user=user_id, tools=None, **kwargs,
        )
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "research.audit.llm_failed",
            user_id=user_id, error=str(exc)[:300],
            latency_ms=int((time.monotonic() - started) * 1000),
        )
        return []

    try:
        raw = (resp.choices[0].message.content or "").strip()
    except (AttributeError, IndexError):
        return []
    if not raw:
        return []

    try:
        parsed = AuditOutput.model_validate_json(raw)
    except (ValidationError, json.JSONDecodeError) as exc:
        log.warning(
            "research.audit.parse_failed",
            user_id=user_id, error=str(exc)[:200], raw_head=raw[:200],
        )
        return []

    log.info(
        "research.audit.done",
        user_id=user_id,
        findings=len(parsed.findings),
        strip=sum(1 for f in parsed.findings if f.suggested_fix == "strip"),
        soften=sum(1 for f in parsed.findings if f.suggested_fix == "soften"),
        annotate=sum(
            1 for f in parsed.findings if f.suggested_fix == "annotate"
        ),
        latency_ms=int((time.monotonic() - started) * 1000),
    )
    return list(parsed.findings)


# ── apply_audit (pure string transform) ──────────────────────────────────────


_SOFTEN_PREFIX = "По доступным источникам, "
_ANNOTATE_SUFFIX = " [†источник не подтверждён]"

# Specific-fact patterns that ``soften`` removes from a paragraph: a
# 4-digit year, an explicit page reference, a quoted span. Removing
# means replacing with a generic placeholder.
_SOFTEN_SPECIFIC_PATTERNS = [
    (re.compile(r"\b1[5-9]\d{2}\b"), "<год>"),
    (re.compile(r"\b20[0-2]\d\b"), "<год>"),
    (re.compile(r"\bстр\.\s*\d+"), "<стр.>"),
    (re.compile(r"\bp\.\s*\d+"), "<p.>"),
]


def _normalise_for_match(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().lower()


def _find_paragraph_index(
    paragraphs: list[str], quote: str
) -> int:
    """Return the index of the first paragraph whose normalised text
    starts with the normalised quote, or -1 when none matches."""
    needle = _normalise_for_match(quote)
    if len(needle) < 8:
        return -1
    for i, p in enumerate(paragraphs):
        if _normalise_for_match(p).startswith(needle[: len(needle)]):
            return i
        # also match if the quote appears anywhere in the first 200
        # chars of the paragraph — handles cases where the model
        # quoted the second sentence
        if needle[:120] in _normalise_for_match(p[:400]):
            return i
    return -1


def _soften_paragraph(p: str) -> str:
    soft = _SOFTEN_PREFIX + p[0].lower() + p[1:] if p else p
    for pattern, replacement in _SOFTEN_SPECIFIC_PATTERNS:
        soft = pattern.sub(replacement, soft)
    return soft


def apply_audit(
    report_md: str, findings: list[AuditFinding]
) -> str:
    """Apply the audit findings to *report_md*. Pure string transform.

    Strategy:
      * Split the report into paragraphs (blank-line delimited).
      * For each finding, locate the paragraph by quote prefix.
      * ``strip`` → remove that paragraph.
      * ``soften`` → prefix «По доступным источникам» and replace
        specific years / page refs with generic placeholders.
      * ``annotate`` → append the [†] footnote marker.
      * ``keep`` / ``ok`` issue → no-op.
    Findings that don't match any paragraph are silently skipped
    (the LLM may have quoted a header or a sub-fragment).
    """
    paragraphs = report_md.split("\n\n")
    drop: set[int] = set()

    for f in findings:
        if f.suggested_fix == "keep" or f.issue == "ok":
            continue
        idx = _find_paragraph_index(paragraphs, f.paragraph_quote)
        if idx < 0:
            continue
        if idx in drop:
            continue
        if f.suggested_fix == "strip":
            drop.add(idx)
        elif f.suggested_fix == "soften":
            paragraphs[idx] = _soften_paragraph(paragraphs[idx])
        elif f.suggested_fix == "annotate":
            paragraphs[idx] = paragraphs[idx].rstrip() + _ANNOTATE_SUFFIX

    out_paragraphs = [
        p for i, p in enumerate(paragraphs) if i not in drop
    ]
    # Collapse any double blank lines created by drops.
    return re.sub(r"\n{3,}", "\n\n", "\n\n".join(out_paragraphs))


__all__ = [
    "AuditFinding",
    "AuditFix",
    "AuditIssue",
    "AuditOutput",
    "apply_audit",
    "audit_report",
]
