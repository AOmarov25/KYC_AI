"""Per-source claim extraction — research-deep-overhaul Phase C.

The orchestrator calls :func:`extract_claims_from_source` once per
fetched source. Output is a schema-validated ``list[ClaimCard]``: every
card structurally cites the source URL and (when present) carries a
verbatim quote from the content.

xgrammar (vLLM's default decoding backend) physically prevents schema
violations. ``drop_unbacked_quotes`` is the second line of defense
against the case where the model paraphrases instead of quoting.

On any failure (LLM exception, malformed JSON, validation exception)
the function returns ``[]`` — graceful degradation. The orchestrator
still has the fetched content; it just won't have cards from this
source. If a step ends with zero cards, the step is marked
``failed_no_evidence`` and synthesis-v2 leaves it empty.
"""

from __future__ import annotations

import json
import time
from copy import deepcopy
from typing import Any

import structlog
from pydantic import ValidationError

from kycai.llm.lite_client import _resolve_client
from kycai.llm.sampling import SAMPLING
from kycai.research.cards import (
    ClaimCard,
    ClaimExtraction,
    build_claim_extraction_schema,
    drop_unbacked_quotes,
)

log = structlog.get_logger(__name__)


_SCHEMA_NAME = "kycai_research_claims"

_SYSTEM_PROMPT = (
    "You are extracting atomic factual or interpretive claims from "
    "ONE web source. Output ONE JSON object with the schema "
    "{{\"claims\": [...]}}.\n"
    "\n"
    "RULES (hard — schema-enforced for the structure, validator-"
    "enforced for the content):\n"
    "  * Every claim MUST be supported by either (a) a verbatim "
    "``quote`` field whose text APPEARS WORD-FOR-WORD in the source "
    "content below, or (b) ``quote=null`` only when you're producing "
    "a high-level SUMMARY claim that paraphrases the entire source "
    "rather than a specific assertion. Default to providing a quote.\n"
    "  * The ``source_url`` field MUST be exactly the URL given in "
    "the user message — copy it character-for-character. Do not "
    "invent or shorten it.\n"
    "  * If the source does NOT mention any of the topic entities "
    "the user supplied, return {{\"claims\": []}} — DO NOT make "
    "claims from training knowledge. The point is to extract what "
    "THIS source says, not what you know.\n"
    "  * 3–10 claims per source is the target range; up to 20 is "
    "allowed if the source is very rich. Quality > quantity.\n"
    "  * ``kind``: factual (verifiable date/name/number), "
    "interpretive (the source's argument/analysis), quote (the "
    "claim itself is a quote), contested (source acknowledges "
    "disagreement). ``confidence``: how confident YOU are that the "
    "source actually says this — high when there's a verbatim "
    "quote, medium for paraphrase, low when extrapolating.\n"
    "  * ``contradicts``: zero or more short summaries of "
    "alternative views the source explicitly contrasts itself "
    "against.\n"
    "  * ``entities``: which user-supplied topic entities this "
    "claim mentions (subset of the user's entities list).\n"
    "  * No prose, no markdown — JSON ONLY.\n"
    "\n"
    "LANGUAGE: write claim/quote text in the source's language. "
    "If the source is in English, English; if in Russian, Russian. "
    "Do NOT translate."
)


def _tune_kwargs(base_kwargs: dict[str, Any]) -> dict[str, Any]:
    """Force ``enable_thinking=False`` (saves the ~1k-token reasoning
    prefix) and clamp temperature low. Same pattern as
    ``synthesis_runner._tune_kwargs_for_synthesis``."""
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


def _build_user_payload(
    *,
    source_url: str,
    source_title: str,
    source_content: str,
    entities: list[str],
    research_question: str,
) -> str:
    """Construct the single user message the extractor sees."""
    ent_str = ", ".join(entities[:12]) if entities else "(none specified)"
    truncated = source_content[:8000]  # 8 KB cap to keep latency bounded
    return (
        f"Research question (for context only — extract from THE "
        f"SOURCE, not from your knowledge):\n{research_question}\n\n"
        f"Topic entities (a claim is irrelevant if it doesn't mention "
        f"at least one): {ent_str}\n\n"
        f"Source URL (use this verbatim in source_url):\n{source_url}\n\n"
        f"Source title: {source_title or '(none)'}\n\n"
        f"Source content (extract claims ONLY from text below):\n"
        f"---BEGIN---\n{truncated}\n---END---"
    )


async def extract_claims_from_source(
    *,
    source_url: str,
    source_title: str,
    source_content: str,
    entities: list[str],
    research_question: str,
    user_id: str,
    api_key: str | None,
    max_tokens: int | None = None,
) -> list[ClaimCard]:
    """Run the schema-validated extractor on one source.

    Returns ``[]`` on any failure mode (LLM error, parse error,
    validation error, every card dropped by the post-validator).
    The caller should treat ``[]`` as "no usable evidence from this
    source" and continue.
    """
    started = time.monotonic()
    base_kwargs = SAMPLING.research_claim_extractor.to_openai_kwargs()
    kwargs = _tune_kwargs(base_kwargs)
    if max_tokens is not None:
        kwargs["max_tokens"] = max_tokens
    schema = build_claim_extraction_schema()
    kwargs["response_format"] = {
        "type": "json_schema",
        "json_schema": {
            "name": _SCHEMA_NAME,
            "schema": schema,
            "strict": True,
        },
    }
    kwargs["tool_choice"] = "none"

    user_payload = _build_user_payload(
        source_url=source_url,
        source_title=source_title,
        source_content=source_content,
        entities=entities,
        research_question=research_question,
    )
    messages = [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {"role": "user", "content": user_payload},
    ]

    try:
        client, _ = _resolve_client(api_key)
        resp = await client.chat.completions.create(
            messages=messages,
            user=user_id,
            tools=None,
            **kwargs,
        )
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "research.extract.llm_failed",
            user_id=user_id,
            url=source_url[:120],
            error=str(exc)[:300],
            latency_ms=int((time.monotonic() - started) * 1000),
        )
        return []

    try:
        raw = (resp.choices[0].message.content or "").strip()
    except (AttributeError, IndexError) as exc:
        log.warning(
            "research.extract.malformed_response",
            user_id=user_id, url=source_url[:120], error=str(exc),
        )
        return []
    if not raw:
        return []

    try:
        as_dict = json.loads(raw)
    except json.JSONDecodeError as exc:
        log.warning(
            "research.extract.json_decode_failed",
            user_id=user_id, url=source_url[:120],
            error=str(exc), raw_head=raw[:200],
        )
        return []

    try:
        parsed = ClaimExtraction.model_validate(as_dict)
    except ValidationError as exc:
        log.warning(
            "research.extract.validation_failed",
            user_id=user_id, url=source_url[:120],
            errors=str(exc)[:300],
        )
        return []

    kept, drop_reasons = drop_unbacked_quotes(
        parsed.claims,
        expected_url=source_url,
        source_content=source_content,
    )
    if drop_reasons:
        log.info(
            "research.extract.dropped",
            user_id=user_id,
            url=source_url[:120],
            kept=len(kept),
            dropped=len(drop_reasons),
            reasons=drop_reasons[:5],
        )
    log.info(
        "research.extract.done",
        user_id=user_id,
        url=source_url[:120],
        kept=len(kept),
        latency_ms=int((time.monotonic() - started) * 1000),
    )
    return kept


__all__ = ["extract_claims_from_source"]
