"""Unit tests for kycai.research.audit — Phase D adversarial pass.

Two layers:

  * ``apply_audit`` — pure string transform, fully unit-testable.
  * ``audit_report`` — the LLM call. Mocked at the resolver level.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from kycai.research import audit as A
from kycai.research.cards import ClaimCard


# ── apply_audit ──────────────────────────────────────────────────────────────


def _finding(quote: str, fix: A.AuditFix, issue: A.AuditIssue = "unsupported") -> A.AuditFinding:
    return A.AuditFinding(
        paragraph_quote=quote,
        issue=issue,
        suggested_fix=fix,
        note="",
        supporting_card_url=None,
    )


def test_apply_audit_strip_removes_paragraph() -> None:
    md = (
        "# Title\n\n"
        "Para A talks about Kant.\n\n"
        "Para B is fabricated and must die.\n\n"
        "Para C is fine."
    )
    findings = [_finding("Para B is fabricated", "strip")]
    out = A.apply_audit(md, findings)
    assert "Para B" not in out
    assert "Para A" in out
    assert "Para C" in out


def test_apply_audit_soften_prefixes_and_strips_specifics() -> None:
    md = (
        "# Title\n\n"
        "Кант читал курс по физике с 1756 года в Кёнигсберге."
    )
    findings = [
        _finding("Кант читал курс по физике с 1756 года", "soften", "overclaim"),
    ]
    out = A.apply_audit(md, findings)
    assert "По доступным источникам" in out
    assert "1756" not in out
    assert "<год>" in out


def test_apply_audit_annotate_adds_footnote() -> None:
    md = "# Title\n\nKant lectured at Königsberg from 1755."
    findings = [
        _finding("Kant lectured at Königsberg", "annotate", "overclaim"),
    ]
    out = A.apply_audit(md, findings)
    assert "[†источник не подтверждён]" in out


def test_apply_audit_keep_is_noop() -> None:
    md = "# Title\n\nKant lectured."
    findings = [_finding("Kant lectured.", "keep", "ok")]
    out = A.apply_audit(md, findings)
    assert out == md


def test_apply_audit_silent_skip_for_unmatched_quote() -> None:
    md = "# Title\n\nReal paragraph."
    findings = [
        _finding("This text doesn't appear anywhere.", "strip"),
    ]
    out = A.apply_audit(md, findings)
    assert "Real paragraph" in out


def test_apply_audit_collapses_excess_blank_lines() -> None:
    md = (
        "Para A about apples.\n\n"
        "Para B about Banana.\n\n"
        "Para C about cherries."
    )
    findings = [_finding("Para B about Banana", "strip")]
    out = A.apply_audit(md, findings)
    # No triple-blank-line gaps after the removal
    assert "\n\n\n" not in out


def test_apply_audit_two_findings_independent_paragraphs() -> None:
    md = (
        "Para A is unsupported.\n\n"
        "Para B is over-claimy 1799.\n\n"
        "Para C is fine."
    )
    findings = [
        _finding("Para A is unsupported.", "strip"),
        _finding("Para B is over-claimy", "soften", "overclaim"),
    ]
    out = A.apply_audit(md, findings)
    assert "Para A" not in out
    assert "По доступным источникам" in out
    assert "Para C" in out
    assert "1799" not in out


# ── audit_report (LLM call) ─────────────────────────────────────────────────


class _FakeMessage:
    def __init__(self, content: str) -> None:
        self.content = content


class _FakeChoice:
    def __init__(self, content: str) -> None:
        self.message = _FakeMessage(content)


class _FakeResponse:
    def __init__(self, content: str) -> None:
        self.choices = [_FakeChoice(content)]


class _FakeChat:
    def __init__(self, content: str) -> None:
        self._content = content
        self.last_kwargs: dict[str, Any] | None = None

    async def create(self, *, messages, user=None, tools=None, **kwargs):
        self.last_kwargs = kwargs
        return _FakeResponse(self._content)


class _FakeClient:
    def __init__(self, content: str) -> None:
        self.chat = type("C", (), {"completions": _FakeChat(content)})()


def _install(monkeypatch: pytest.MonkeyPatch, content: str) -> _FakeClient:
    fc = _FakeClient(content)
    monkeypatch.setattr(
        A, "_resolve_client", lambda api_key, settings=None: (fc, False)
    )
    return fc


def _card() -> ClaimCard:
    return ClaimCard(
        claim="Kant lectured at Königsberg from 1755.",
        kind="factual",
        confidence="high",
        source_url="https://en.wikipedia.org/wiki/Kant",
    )


@pytest.mark.asyncio
async def test_audit_returns_findings_on_clean_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = {
        "findings": [
            {
                "paragraph_quote": "Kant lectured at Königsberg from 1755.",
                "issue": "ok",
                "supporting_card_url": "https://en.wikipedia.org/wiki/Kant",
                "suggested_fix": "keep",
                "note": "",
            }
        ]
    }
    _install(monkeypatch, json.dumps(payload))
    out = await A.audit_report(
        report_md="some report",
        cards=[_card()],
        user_id="tg:1",
        api_key=None,
    )
    assert len(out) == 1
    assert out[0].issue == "ok"


@pytest.mark.asyncio
async def test_audit_empty_when_no_cards() -> None:
    """Audit must short-circuit before any LLM call when there's
    nothing to verify against."""
    out = await A.audit_report(
        report_md="report",
        cards=[],
        user_id="tg:1",
        api_key=None,
    )
    assert out == []


@pytest.mark.asyncio
async def test_audit_returns_empty_on_malformed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install(monkeypatch, "this is not json")
    out = await A.audit_report(
        report_md="report",
        cards=[_card()],
        user_id="tg:1",
        api_key=None,
    )
    assert out == []


@pytest.mark.asyncio
async def test_audit_returns_empty_on_llm_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Boom:
        async def create(self, **kw):
            raise RuntimeError("vLLM offline")

    class _BoomClient:
        chat = type("C", (), {"completions": _Boom()})()

    monkeypatch.setattr(
        A, "_resolve_client", lambda api_key, settings=None: (_BoomClient(), False)
    )
    out = await A.audit_report(
        report_md="report",
        cards=[_card()],
        user_id="tg:1",
        api_key=None,
    )
    assert out == []


@pytest.mark.asyncio
async def test_audit_uses_response_format_with_audit_schema(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fc = _install(monkeypatch, '{"findings": []}')
    await A.audit_report(
        report_md="report",
        cards=[_card()],
        user_id="tg:1",
        api_key=None,
    )
    kw = fc.chat.completions.last_kwargs
    rf = kw.get("response_format")
    assert rf and rf["type"] == "json_schema"
    assert rf["json_schema"]["name"] == "kycai_research_audit"
    assert kw["tool_choice"] == "none"
