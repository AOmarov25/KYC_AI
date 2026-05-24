"""Structured synthesis output for the reasoning lane.

Operator incident chain 2026-04-27 (PyInstaller advisory → fake zip →
fake delete → fake micro run → fake cloud transfer): the abliterated
``Huihui-Qwen3.6-35B-A3B-abliterated-NVFP4`` model regularly fabricates
tool-result narratives instead of calling tools, when ``tool_choice``
is left at ``"auto"`` and conversation history is long.

Reactive defenses (``honesty.py`` regex categories, intent-detector
forced ``tool_choice``) caught individual symptoms but not the class.
This module replaces the agent loop's *synthesis turn* (final reply
text) with a structured-output call validated programmatically against
``tools_succeeded``.

Pipeline:

  1. ``build_dynamic_schema(succeeded_tools)`` materialises a JSON
     Schema where ``OutcomeLine.cite_tool`` is enum-constrained to the
     tools that actually succeeded this turn.
  2. The synthesis LLM call passes that schema as
     ``response_format={"type":"json_schema", ...}``. xgrammar (vLLM
     default decoding backend) physically prevents tokens that would
     violate the schema — the model **cannot** sample
     ``cite_tool="cloud_delete"`` if ``cloud_delete`` is not in
     ``tools_succeeded``.
  3. The response is parsed into :class:`SynthesisOutput`. Any line
     that survives the structural pass already cites a real tool call.
  4. :func:`render_synthesis` turns the validated dataclass into the
     final text shown to the user (markdown, with tool-family emojis).

Trade-offs documented in ``docs/plans/guided-synthesis.md``.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from pydantic import BaseModel, Field, model_validator


# ── data classes ────────────────────────────────────────────────────


class OutcomeLine(BaseModel):
    """One past-tense action claim. Must cite a tool call this turn."""

    verb: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description=(
            "Past-tense verb in the user's language: «удалил», «saved», "
            "«создал», «moved», «ran». Free-form."
        ),
    )
    object: str = Field(
        ...,
        max_length=512,
        description=(
            "What was acted on — filename / folder / target. May be "
            "empty for global actions like 'listed your cloud root'."
        ),
    )
    cite_tool: str = Field(
        ...,
        description=(
            "EXACT tool name backing this claim. Schema enum is built "
            "dynamically from ``tools_succeeded`` per call so the model "
            "physically cannot cite a tool it didn't actually invoke."
        ),
    )
    detail: str | None = Field(
        default=None,
        max_length=256,
        description=(
            "Optional addendum: «28 KB», «as backup.zip», «in /workspace»."
        ),
    )


class ContextLine(BaseModel):
    """Descriptive narrative line. Past-tense first-person action
    claims are NOT allowed here (they belong in ``outcome_lines``).
    Honesty.py is applied to the rendered text of these lines as a
    secondary safety net."""

    text: str = Field(..., min_length=1, max_length=2000)


class SynthesisOutput(BaseModel):
    """Complete validated synthesis-turn output."""

    outcome_lines: list[OutcomeLine] = Field(default_factory=list)
    context_lines: list[ContextLine] = Field(default_factory=list)
    refusal: str | None = Field(
        default=None,
        max_length=1000,
        description=(
            "Set ONLY when the user's request could not be fulfilled "
            "(tool error, ambiguous request, missing prerequisite). "
            "When set, ``outcome_lines`` MUST be empty."
        ),
    )

    @model_validator(mode="after")
    def _refusal_excludes_outcomes(self) -> "SynthesisOutput":
        if self.refusal is not None and self.outcome_lines:
            raise ValueError(
                "refusal must be empty when outcome_lines is non-empty"
            )
        return self


# ── dynamic schema construction ─────────────────────────────────────


def build_dynamic_schema(succeeded_tools: list[str]) -> dict[str, Any]:
    """Materialise the JSON Schema the synthesis call must conform to.

    The pydantic-generated base schema has ``cite_tool`` as a free
    string. We rewrite that to an enum constrained to the exact set of
    tools that succeeded this turn — that's the structural guarantee
    against fabricated claims.

    Edge case: if ``succeeded_tools`` is empty (no tool was usefully
    invoked this turn), tighten ``outcome_lines.maxItems`` to 0 — the
    only honest outputs are an all-context-lines reply or a refusal.
    """
    base = deepcopy(SynthesisOutput.model_json_schema())

    # OutcomeLine schema may live at $defs/OutcomeLine in pydantic 2.x.
    defs = base.get("$defs") or base.get("definitions") or {}
    outcome_def = defs.get("OutcomeLine")
    if outcome_def is None:
        # Fallback: inline (older pydantic). Walk the array items.
        outcome_def = (
            base["properties"]["outcome_lines"].get("items") or {}
        )

    cite = outcome_def.get("properties", {}).get("cite_tool")
    if cite is None:
        raise RuntimeError(
            "OutcomeLine.cite_tool not found in generated schema — "
            "pydantic layout changed; revisit build_dynamic_schema"
        )

    if succeeded_tools:
        cite["enum"] = list(succeeded_tools)
    else:
        # No tools succeeded → outcome_lines must stay empty. We tighten
        # both ends: make cite_tool a single-value enum so generation
        # is unambiguous AND cap maxItems on the array.
        cite["enum"] = [""]
        base["properties"]["outcome_lines"]["maxItems"] = 0

    return base


# ── renderer (SynthesisOutput → user-facing text) ──────────────────


# Bullet emojis per tool family — visual signal to the user. Falls
# back to ✅ for any tool not in the map.
_TOOL_EMOJI: dict[str, str] = {
    # cloud surface
    "cloud_delete": "🗑️",
    "cloud_write": "💾",
    "cloud_save_attachment": "💾",
    "cloud_archive": "📦",
    "cloud_extract": "📂",
    "cloud_list": "📋",
    "cloud_read": "📖",
    "cloud_search": "🔍",
    # vault surface
    "vault_create_note": "📝",
    "vault_update_note": "✏️",
    "vault_append_note": "✏️",
    "vault_delete_note": "🗑️",
    "vault_get_note": "📖",
    "vault_list_notes": "📋",
    "vault_search": "🔍",
    "vault_move_note": "📂",
    "vault_list_backlinks": "🔗",
    "vault_find_broken_links": "🔗",
    "vault_get_revision_history": "🕐",
    "vault_rollback_revision": "↩️",
    "vault_ingest_url": "🌐",
    # micro / sandbox
    "micro_run": "▶️",
    "micro_write": "💾",
    "micro_read": "📖",
    "micro_ls": "📋",
    "micro_status": "🔧",
    # delivery / utility
    "build_file": "📄",
    "web_search": "🔍",
    "web_fetch": "🌐",
    "weather_fetch": "☁️",
    "chat_recall": "💬",
    "spawn_subagent": "🤖",
}

_DEFAULT_EMOJI = "✅"

_EMPTY_FALLBACK_RU = (
    "Не смог сформировать ответ — повторите запрос явно "
    "(например, «удали папку archive»)."
)


def _format_outcome(line: OutcomeLine) -> str:
    """One outcome line → '<emoji> <verb> <object> [(<detail>)]'."""
    emoji = _TOOL_EMOJI.get(line.cite_tool, _DEFAULT_EMOJI)
    parts = [emoji, line.verb]
    if line.object:
        parts.append(line.object)
    line_str = " ".join(parts).rstrip()
    if line.detail:
        line_str += f" ({line.detail})"
    return line_str


def render_synthesis(out: SynthesisOutput) -> str:
    """Convert a validated :class:`SynthesisOutput` into the final
    Telegram-bound markdown string.

    Refusal short-circuits everything. Otherwise:
      * outcome_lines render as bullet-emoji lines
      * a blank line separates outcomes from narrative when both exist
      * context_lines render as plain paragraphs
      * fully empty output → generic Russian fallback
    """
    if out.refusal:
        return out.refusal

    parts: list[str] = []
    for ol in out.outcome_lines:
        parts.append(_format_outcome(ol))

    if out.outcome_lines and out.context_lines:
        parts.append("")  # blank separator

    for cl in out.context_lines:
        parts.append(cl.text)

    if not parts:
        return _EMPTY_FALLBACK_RU
    return "\n".join(parts)


__all__ = [
    "ContextLine",
    "OutcomeLine",
    "SynthesisOutput",
    "build_dynamic_schema",
    "render_synthesis",
]
