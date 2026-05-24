"""Tests for the guided-synthesis schema + renderer.

See ``docs/plans/guided-synthesis.md`` §5–6 for design rationale.
The structural guarantees this suite pins:

  * ``cite_tool`` enum is built dynamically from the tools that
    succeeded this turn.
  * ``refusal`` and ``outcome_lines`` are mutually exclusive.
  * Empty-success path tightens ``outcome_lines.maxItems = 0``.
  * Renderer produces stable, readable output for every legal
    SynthesisOutput shape.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from kycai.agents.synthesis_schema import (
    ContextLine,
    OutcomeLine,
    SynthesisOutput,
    _DEFAULT_EMOJI,
    _TOOL_EMOJI,
    build_dynamic_schema,
    render_synthesis,
)


# ── pydantic model behaviour ────────────────────────────────────────


def test_outcome_line_minimal():
    ol = OutcomeLine(verb="Удалил", object="archive", cite_tool="cloud_delete")
    assert ol.verb == "Удалил"
    assert ol.detail is None


def test_outcome_line_rejects_empty_verb():
    with pytest.raises(ValidationError):
        OutcomeLine(verb="", object="x", cite_tool="cloud_delete")


def test_outcome_line_caps_field_lengths():
    with pytest.raises(ValidationError):
        OutcomeLine(verb="x" * 65, object="y", cite_tool="cloud_delete")
    with pytest.raises(ValidationError):
        OutcomeLine(verb="x", object="y" * 513, cite_tool="cloud_delete")
    with pytest.raises(ValidationError):
        OutcomeLine(
            verb="x", object="y", cite_tool="cloud_delete",
            detail="z" * 257,
        )


def test_synthesis_output_empty_is_legal():
    SynthesisOutput()  # all defaults — used when nothing happened


def test_refusal_excludes_outcomes():
    # refusal alone — fine
    SynthesisOutput(refusal="couldn't")
    # outcomes alone — fine
    SynthesisOutput(
        outcome_lines=[OutcomeLine(verb="x", object="y", cite_tool="z")],
    )
    # both at once — invalid
    with pytest.raises(ValidationError):
        SynthesisOutput(
            outcome_lines=[OutcomeLine(verb="x", object="y", cite_tool="z")],
            refusal="conflict",
        )


# ── dynamic schema builder ──────────────────────────────────────────


def _cite_field(schema: dict) -> dict:
    """Locate the OutcomeLine.cite_tool sub-schema regardless of
    whether pydantic emitted it as $defs or inline."""
    defs = schema.get("$defs") or schema.get("definitions") or {}
    if "OutcomeLine" in defs:
        return defs["OutcomeLine"]["properties"]["cite_tool"]
    return schema["properties"]["outcome_lines"]["items"]["properties"]["cite_tool"]


def test_build_dynamic_schema_writes_enum():
    schema = build_dynamic_schema(["cloud_delete", "cloud_list", "micro_run"])
    cite = _cite_field(schema)
    assert cite.get("enum") == ["cloud_delete", "cloud_list", "micro_run"]


def test_build_dynamic_schema_empty_succeeded():
    """Zero successful tools → outcome_lines must remain empty."""
    schema = build_dynamic_schema([])
    cap = schema["properties"]["outcome_lines"].get("maxItems")
    assert cap == 0
    cite = _cite_field(schema)
    # Single-element enum so generation is unambiguous (the array is
    # forced empty anyway, but the inner schema must still be valid).
    assert cite.get("enum") == [""]


def test_build_dynamic_schema_preserves_refusal_field():
    schema = build_dynamic_schema(["cloud_delete"])
    assert "refusal" in schema["properties"]


def test_build_dynamic_schema_does_not_mutate_inputs():
    """Repeated calls must not alias the previous enum list."""
    s1 = build_dynamic_schema(["a", "b"])
    s2 = build_dynamic_schema(["c"])
    cite1 = _cite_field(s1)
    cite2 = _cite_field(s2)
    assert cite1["enum"] == ["a", "b"]
    assert cite2["enum"] == ["c"]


# ── renderer ────────────────────────────────────────────────────────


def test_render_outcome_only_uses_tool_emoji():
    out = SynthesisOutput(
        outcome_lines=[
            OutcomeLine(verb="Удалил", object="archive", cite_tool="cloud_delete"),
        ],
    )
    text = render_synthesis(out)
    assert text.startswith(_TOOL_EMOJI["cloud_delete"])
    assert "Удалил archive" in text


def test_render_outcome_with_detail():
    out = SynthesisOutput(
        outcome_lines=[
            OutcomeLine(
                verb="Сохранил", object="report.pdf", cite_tool="cloud_write",
                detail="28 KB",
            ),
        ],
    )
    text = render_synthesis(out)
    assert "(28 KB)" in text


def test_render_outcome_with_empty_object():
    """Cloud_list with no specific object — still renders cleanly."""
    out = SynthesisOutput(
        outcome_lines=[
            OutcomeLine(verb="Перечитал", object="", cite_tool="cloud_list"),
        ],
    )
    text = render_synthesis(out)
    assert "Перечитал" in text
    # No double-space artefact from empty object
    assert "  " not in text.replace("\n", " ").replace("\t", "")


def test_render_unknown_tool_uses_default_emoji():
    out = SynthesisOutput(
        outcome_lines=[
            OutcomeLine(verb="X", object="Y", cite_tool="exotic_tool"),
        ],
    )
    text = render_synthesis(out)
    assert text.startswith(_DEFAULT_EMOJI)


def test_render_outcome_plus_context_separator():
    out = SynthesisOutput(
        outcome_lines=[
            OutcomeLine(verb="Удалил", object="archive", cite_tool="cloud_delete"),
        ],
        context_lines=[ContextLine(text="Сейчас в корне 2 файла.")],
    )
    text = render_synthesis(out)
    # Blank line between outcome block and context block
    assert "\n\n" in text


def test_render_context_only():
    out = SynthesisOutput(
        context_lines=[
            ContextLine(text="В корне: a.py, b.csv."),
            ContextLine(text="Размеры суммарно — 32 KB."),
        ],
    )
    text = render_synthesis(out)
    assert "В корне: a.py, b.csv." in text
    assert "Размеры суммарно — 32 KB." in text


def test_render_refusal_short_circuits():
    out = SynthesisOutput(refusal="Не нашёл папку.")
    assert render_synthesis(out) == "Не нашёл папку."


def test_render_empty_returns_generic_fallback():
    out = SynthesisOutput()
    text = render_synthesis(out)
    assert "Не смог сформировать ответ" in text


# ── tool emoji map sanity ───────────────────────────────────────────


def test_emoji_map_covers_main_tool_families():
    """Make sure we don't quietly lose an emoji when adding a new tool."""
    must_have = {
        "cloud_delete", "cloud_write", "cloud_archive", "cloud_extract",
        "vault_create_note", "vault_delete_note",
        "micro_run", "micro_write", "build_file",
    }
    missing = must_have - set(_TOOL_EMOJI)
    assert not missing, f"missing emoji for: {missing}"
