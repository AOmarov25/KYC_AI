"""Guided-synthesis runner for the reasoning lane.

Replaces the agent-loop synthesis-turn (final reply text) with a
JSON-schema-validated SynthesisOutput. xgrammar (vLLM default decoding
backend) physically prevents the model from sampling tokens that
violate the schema — including, critically, an outcome line that
cites a tool not in this turn's ``tools_succeeded`` set.

This module exposes one public coroutine, :func:`run_guided_synthesis`,
called by ``agent_loop`` when:

  * the configured lane is ``"reasoning"``,
  * ``settings.guided_synthesis_enabled`` is True,
  * the agent loop has produced at least one successful tool result
    this turn (otherwise there's nothing to validate against).

On any failure (vLLM error, malformed JSON, pydantic validation
exception, or every line dropped by the validator) the runner
returns ``None``. The caller is expected to fall through to the
existing free-form path with ``honesty.py`` as the secondary safety
net — graceful degradation, never a blank reply.

See ``docs/plans/guided-synthesis.md`` for the full design.
"""

from __future__ import annotations

import json
import time
from copy import deepcopy
from typing import Any

import structlog
from pydantic import ValidationError

from kycai.agents.synthesis_schema import (
    OutcomeLine,
    SynthesisOutput,
    build_dynamic_schema,
    render_synthesis,
)

log = structlog.get_logger(__name__)


_SCHEMA_NAME = "kycai_synthesis_output"

# Phase F.5 2026-04-27 — perf tuning. Initial defaults (2048 tokens, full
# history, temperature inherited from reasoning profile = 1.0) added a
# 5–6 s tail per synthesis-using turn. Tightening:
#   * 2048 → 768: realistic structured output is 5–15 lines (~200–400
#     tokens). 768 leaves 2× headroom and stops vLLM reserving more.
#   * temperature 1.0 → 0.0: we don't want creativity here — only
#     well-formed JSON in the user's language.
#   * Trim history to system + last user + tool results from THIS turn:
#     synthesis only needs to know what the user asked and what tools
#     came back, not 30 prior messages.
_DEFAULT_MAX_TOKENS = 768
_SYNTHESIS_TEMPERATURE = 0.0


def _tune_kwargs_for_synthesis(base_kwargs: dict[str, Any]) -> dict[str, Any]:
    """Return a deep-copied kwargs dict tuned for the synthesis call.

    Overrides applied (rationale in module docstring + perf comment
    above):
      * ``extra_body.chat_template_kwargs.enable_thinking = False``
        so the Qwen3 reasoning-trace prefix doesn't fire (saves
        ~1000 tokens / 5–9 s).
      * ``temperature = 0.0`` — synthesis is deterministic JSON
        emission; nothing to be creative about.
      * Strip incompatible sampling overrides (``presence_penalty``,
        ``top_p``, ``top_k``) — keep only what makes sense for a
        deterministic structured-output call.
    """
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
    out["temperature"] = _SYNTHESIS_TEMPERATURE
    return out


def _trim_to_current_turn(
    messages: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Keep only what's needed for synthesis: the leading system
    message + everything from the most recent user message onward.

    Synthesis context = "what did the user ask THIS turn + what came
    back from the tools we just ran." Earlier conversation history
    is irrelevant for the structured rewrite and adds prompt-eval
    latency (~30 prior messages = ~5–10K tokens of context).

    The leading system message is preserved because the runner later
    appends the synthesis contract to its content (LiteLLM rejects
    system messages anywhere except index 0).
    """
    if not messages:
        return messages

    # Find the index of the LAST user message.
    last_user_idx: int | None = None
    for i, m in enumerate(messages):
        if m.get("role") == "user":
            last_user_idx = i

    if last_user_idx is None or last_user_idx == 0:
        # Nothing to trim — either no user msg, or it's already at
        # index 0 (no leading system).
        return list(messages)

    head_system = []
    if messages[0].get("role") == "system":
        head_system = [messages[0]]
    return [*head_system, *messages[last_user_idx:]]


def _validate_outcomes(
    parsed: SynthesisOutput,
    succeeded_tools: set[str],
    *,
    user_id: str | None,
) -> SynthesisOutput:
    """Drop any outcome line whose ``cite_tool`` is not in
    ``succeeded_tools``.

    Should be a no-op when xgrammar is honoring the dynamic enum, but
    we double-check defensively so a future xgrammar regression /
    grammar-bypass mode can never let a fabricated claim through.
    """
    kept: list[OutcomeLine] = []
    for line in parsed.outcome_lines:
        if line.cite_tool in succeeded_tools:
            kept.append(line)
            continue
        log.warning(
            "synthesis.validation_dropped_line",
            user_id=user_id,
            line_kind="outcome",
            cite_tool=line.cite_tool,
            verb=line.verb,
            object=line.object[:80],
            reason="cite_tool_not_in_tools_succeeded",
        )
    if len(kept) == len(parsed.outcome_lines):
        return parsed
    # If we just dropped the only thing keeping refusal-vs-outcome
    # mutex valid (refusal=None and outcomes had content), construct
    # a new SynthesisOutput; pydantic will revalidate cleanly.
    return SynthesisOutput(
        outcome_lines=kept,
        context_lines=parsed.context_lines,
        refusal=parsed.refusal,
    )


_SYSTEM_GUIDANCE = (
    "You are finalising a reply to the user. The agent loop has "
    "already run; the tools listed below succeeded this turn. "
    "Output a SynthesisOutput JSON object that BOTH (a) records "
    "what was done AND (b) shows the user the actual data they "
    "asked for.\n\n"
    "FIELDS — schema-enforced:\n"
    "  * outcome_lines — ONE entry per ACTION you want to mention. "
    "verb = past-tense in the user's language («удалил», «showed», "
    "«ran»). object = concrete target («папку archive», «report.pdf», "
    "«/») — keep short, NEVER write «....» or «...» as a placeholder; "
    "use empty string «» if there's no specific target. cite_tool "
    "MUST come from the enum (only tools that actually succeeded).\n"
    "  * context_lines — the ACTUAL DATA the user asked for: file "
    "listings, snippets from cloud_read / micro_read results, "
    "stdout from micro_run, web_search summaries, etc. Render them "
    "as human-readable lines (one entry per logical line; bullets "
    "and emoji are fine). DO NOT repeat outcome_line text here.\n"
    "  * refusal — set ONLY when the request could not be fulfilled "
    "(tool error, missing prerequisite, ambiguity). When set, "
    "outcome_lines MUST be empty.\n\n"
    "EXAMPLE — user asked to list cloud, cloud_list succeeded with "
    "two files:\n"
    "  {\n"
    '    "outcome_lines": [{"verb": "Показал", "object": "облако", '
    '"cite_tool": "cloud_list"}],\n'
    '    "context_lines": [\n'
    '      {"text": "📄 sleep_analysis.py · 3.6 KB"},\n'
    '      {"text": "📄 Workout_Routine.csv · 28.3 KB"}\n'
    "    ]\n"
    "  }\n\n"
    "Reply ONLY with the JSON. No prose around it."
)


def _build_synthesis_messages(
    base_messages: list[dict[str, Any]],
    succeeded_tools: list[str],
) -> list[dict[str, Any]]:
    """Produce the messages list for the synthesis call.

    LiteLLM / vLLM reject conversations where a system message
    appears anywhere except index 0 (BadRequest 400, observed
    2026-04-27). We therefore EXTEND the existing system message
    (which kus-reasoning always has at index 0) by appending the
    structured-output contract to its content. If somehow there is
    no leading system message, we insert a fresh one at index 0.

    The schema itself is enforced at the decoder level — this
    prompt addendum is just a hint so the model doesn't emit
    bizarre field combinations.
    """
    succeeded_summary = (
        ", ".join(succeeded_tools) if succeeded_tools
        else "(no tools succeeded — only context_lines or refusal allowed)"
    )
    addendum = (
        "\n\n──── SYNTHESIS CONTRACT (this turn only) ────\n"
        f"{_SYSTEM_GUIDANCE}\n\n"
        f"Tools that succeeded this turn: {succeeded_summary}"
    )

    out = [dict(m) for m in base_messages]   # shallow-copy each msg
    if out and out[0].get("role") == "system":
        original = out[0].get("content") or ""
        out[0]["content"] = original + addendum
    else:
        out.insert(0, {"role": "system", "content": addendum.lstrip()})
    return out


async def run_guided_synthesis(
    *,
    client: Any,
    base_kwargs: dict[str, Any],
    messages: list[dict[str, Any]],
    succeeded_tools: list[str],
    user_id: str | None = None,
    max_tokens: int | None = None,
) -> tuple[str, dict[str, Any]] | None:
    """Run one guided-synthesis call.

    Returns ``(rendered_text, debug_info)`` on success, ``None`` on
    any failure (caller should fall through to free-form path).

    Args:
        client: OpenAI-compatible async client (LiteLLM proxy via
            ``openai.AsyncOpenAI``).
        base_kwargs: existing call kwargs from
            ``SAMPLING.by_role("reasoning").to_openai_kwargs()``.
            We deep-copy and override ``extra_body`` /
            ``response_format``.
        messages: full conversation messages list at synthesis time.
        succeeded_tools: tool names that returned ``ok``-shape
            results this turn (no ``error`` key). Order matters
            only for the dynamic-enum readability.
        user_id: for logging.
        max_tokens: optional override; defaults to 2048 (typical
            synthesis output is short, but JSON pretty-printing can
            inflate it).
    """
    started = time.monotonic()

    # ── build call kwargs ──
    kwargs = _tune_kwargs_for_synthesis(base_kwargs)
    schema = build_dynamic_schema(succeeded_tools)
    kwargs["response_format"] = {
        "type": "json_schema",
        "json_schema": {
            "name": _SCHEMA_NAME,
            "schema": schema,
            # ``strict`` is what the OpenAI client honours; vLLM uses
            # ``schema`` directly via xgrammar regardless.
            "strict": True,
        },
    }
    # Synthesis must not emit further tool calls.
    kwargs["tool_choice"] = "none"
    kwargs["max_tokens"] = max_tokens or _DEFAULT_MAX_TOKENS

    trimmed = _trim_to_current_turn(messages)
    msgs = _build_synthesis_messages(trimmed, succeeded_tools)
    succeeded_set = set(succeeded_tools)

    log.info(
        "synthesis.guided_attempted",
        user_id=user_id,
        succeeded_tools_count=len(succeeded_tools),
        max_tokens=kwargs["max_tokens"],
    )

    # ── call vLLM ──
    try:
        resp = await client.chat.completions.create(
            messages=msgs,
            tools=None,  # synthesis must not generate further tool calls
            user=user_id,
            **kwargs,
        )
    except Exception as exc:  # noqa: BLE001 — broad on purpose
        log.warning(
            "synthesis.llm_call_failed",
            user_id=user_id,
            error=str(exc)[:300],
            latency_ms=int((time.monotonic() - started) * 1000),
        )
        return None

    # ── extract content ──
    try:
        msg = resp.choices[0].message
        raw = (msg.content or "").strip()
    except (AttributeError, IndexError) as exc:
        log.warning(
            "synthesis.malformed_response",
            user_id=user_id, error=str(exc),
        )
        return None
    if not raw:
        log.warning("synthesis.empty_content", user_id=user_id)
        return None

    # ── parse + validate ──
    try:
        as_dict = json.loads(raw)
    except json.JSONDecodeError as exc:
        log.warning(
            "synthesis.json_parse_failed",
            user_id=user_id,
            error=str(exc),
            raw_preview=raw[:200],
        )
        return None

    try:
        parsed = SynthesisOutput.model_validate(as_dict)
    except ValidationError as exc:
        log.warning(
            "synthesis.pydantic_validation_failed",
            user_id=user_id,
            error=str(exc)[:300],
            raw_preview=raw[:200],
        )
        return None

    parsed = _validate_outcomes(
        parsed, succeeded_set, user_id=user_id,
    )

    # If validation gutted everything → caller should fall back.
    has_anything = (
        bool(parsed.outcome_lines)
        or bool(parsed.context_lines)
        or bool(parsed.refusal)
    )
    if not has_anything:
        log.warning(
            "synthesis.empty_after_validation",
            user_id=user_id,
        )
        return None

    rendered = render_synthesis(parsed)
    elapsed_ms = int((time.monotonic() - started) * 1000)
    log.info(
        "synthesis.guided_succeeded",
        user_id=user_id,
        latency_ms=elapsed_ms,
        outcome_count=len(parsed.outcome_lines),
        context_count=len(parsed.context_lines),
        refused=parsed.refusal is not None,
    )

    debug = {
        "outcome_count": len(parsed.outcome_lines),
        "context_count": len(parsed.context_lines),
        "refused": parsed.refusal is not None,
        "latency_ms": elapsed_ms,
    }
    return rendered, debug


__all__ = ["run_guided_synthesis"]
