"""Unit tests for the Phase 14 ``/research`` workflow.

Three layers:

* :mod:`kycai.research.models` — dataclass round-trip + caps.
* :mod:`kycai.research.quotas` — Redis counter happy / exceeded /
  unlimited paths via a tiny fake.
* :mod:`kycai.research.orchestrator` — JSON parsing + the
  free-form plan editor (no LLM calls — those are integration-tested).
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from kycai.research import models as M
from kycai.research import orchestrator as O
from kycai.research.quotas import (
    ResearchQuotaExceeded,
    consume,
    current_month,
    peek_quota,
)


# ── models ─────────────────────────────────────────────────────────────────


def test_session_round_trips_through_dict() -> None:
    s = M.ResearchSessionState(
        session_id="abc-123",
        tid=42,
        question="What is the ROI of EVs in 2026?",
    )
    s.clarify.append(M.ClarifyTurn(question="Region?", answer="EU"))
    s.plan.append(
        M.PlanStep(
            title="Survey EU EV market",
            description="Pull 2023-26 sales figures",
            status="done",
            sources_found=8,
            sources_fetched=5,
        )
    )
    s.delivery_format = "docx"
    s.target_pages = 12
    s.target_sources = 25
    s.entities = ["EU", "EV"]
    blob = s.to_dict()
    s2 = M.ResearchSessionState.from_dict(blob)
    assert s2.session_id == s.session_id
    assert s2.tid == s.tid
    assert s2.delivery_format == "docx"
    assert s2.clarify[0].question == "Region?"
    assert s2.clarify[0].answer == "EU"
    assert s2.plan[0].title == "Survey EU EV market"
    assert s2.plan[0].status == "done"
    assert s2.plan[0].sources_fetched == 5
    assert s2.target_pages == 12
    assert s2.target_sources == 25
    assert s2.entities == ["EU", "EV"]


def test_caps_match_the_spec() -> None:
    assert M.MAX_CLARIFY_ROUNDS == 15
    assert M.SESSION_TTL_SECONDS == 24 * 60 * 60


def test_keys_are_per_user() -> None:
    assert M.session_key(7) == "kycai:research:session:tg:7"
    assert (
        M.quota_key(7, "2026-04") == "kycai:research:quota:tg:7:2026-04"
    )


# ── quotas ─────────────────────────────────────────────────────────────────


class _FakeRedis:
    """Just enough Redis to satisfy ``peek_quota`` / ``consume``."""

    def __init__(self) -> None:
        self.kv: dict[str, int] = {}
        self.ttls: dict[str, int] = {}

    async def get(self, key: str):
        v = self.kv.get(key)
        return None if v is None else str(v)

    async def incr(self, key: str) -> int:
        self.kv[key] = self.kv.get(key, 0) + 1
        return self.kv[key]

    async def expire(self, key: str, ttl: int) -> bool:
        self.ttls[key] = ttl
        return True


@pytest.mark.asyncio
async def test_peek_returns_zero_for_fresh_user() -> None:
    used, cap = await peek_quota(_FakeRedis(), tid=1, plan="pro")
    assert used == 0
    assert cap == 10


@pytest.mark.asyncio
async def test_peek_raises_for_disabled_tier() -> None:
    with pytest.raises(ResearchQuotaExceeded) as ei:
        await peek_quota(_FakeRedis(), tid=1, plan="free")
    assert ei.value.cap == 0


@pytest.mark.asyncio
async def test_peek_raises_when_capped() -> None:
    redis = _FakeRedis()
    redis.kv[M.quota_key(1, current_month())] = 10
    with pytest.raises(ResearchQuotaExceeded) as ei:
        await peek_quota(redis, tid=1, plan="pro")
    assert ei.value.used == 10
    assert ei.value.cap == 10


@pytest.mark.asyncio
async def test_peek_passes_for_enterprise_unlimited() -> None:
    redis = _FakeRedis()
    redis.kv[M.quota_key(1, current_month())] = 10_000
    used, cap = await peek_quota(redis, tid=1, plan="enterprise")
    assert cap == -1
    # used reported for telemetry but the gate passes.
    assert used == 10_000


@pytest.mark.asyncio
async def test_consume_increments_and_sets_ttl() -> None:
    redis = _FakeRedis()
    n = await consume(redis, tid=1)
    assert n == 1
    n2 = await consume(redis, tid=1)
    assert n2 == 2
    # TTL must be set, and must be >= 60 (quota cap on minimum).
    key = M.quota_key(1, current_month())
    assert key in redis.ttls
    assert redis.ttls[key] >= 60


# ── orchestrator: free-form plan editor ────────────────────────────────────


def test_replace_plan_handles_dashed_lines() -> None:
    s = M.ResearchSessionState(
        session_id="x", tid=1, question="q",
    )
    new = O.replace_plan(
        session=s,
        free_form="- Pull EU sales 2023-26\n- Compare to US\n- Forecast 2027",
    )
    assert len(new) == 3
    assert new[0].title.startswith("Pull EU sales")
    assert s.state == M.AWAITING_PLAN_APPROVAL


def test_replace_plan_handles_numbered_lines() -> None:
    s = M.ResearchSessionState(
        session_id="x", tid=1, question="q",
    )
    new = O.replace_plan(
        session=s,
        free_form="1. Survey market\n2) Compute ROI\n3. Write up",
    )
    assert [step.title for step in new] == [
        "Survey market", "Compute ROI", "Write up",
    ]


def test_replace_plan_falls_back_to_existing_when_empty() -> None:
    s = M.ResearchSessionState(
        session_id="x", tid=1, question="q",
    )
    s.plan = [M.PlanStep(title="Existing")]
    new = O.replace_plan(session=s, free_form="   \n\n   ")
    assert new[0].title == "Existing"


def test_replace_plan_caps_at_max_steps() -> None:
    s = M.ResearchSessionState(
        session_id="x", tid=1, question="q",
    )
    free_form = "\n".join(f"- step {i}" for i in range(M.MAX_PLAN_STEPS + 5))
    new = O.replace_plan(session=s, free_form=free_form)
    assert len(new) == M.MAX_PLAN_STEPS


# ── orchestrator: json fence stripper ──────────────────────────────────────


def test_strip_json_fence_removes_backticks() -> None:
    assert O._strip_json_fence("```json\n{\"a\": 1}\n```") == '{"a": 1}'
    assert O._strip_json_fence("```{\"a\":1}```") == '{"a":1}'
    assert O._strip_json_fence('{"a":1}') == '{"a":1}'


# ── plans capability flags ─────────────────────────────────────────────────


def test_plans_research_quota_flags() -> None:
    from kycai.config.plans import get_research_quota, has_research

    assert get_research_quota("free") == 0
    assert get_research_quota("pro") == 10
    assert get_research_quota("enterprise") == -1
    assert get_research_quota("admin") == -1
    assert has_research("free") is False
    assert has_research("pro") is True
    assert has_research("enterprise") is True


# ── orchestrator: force_plan flag ──────────────────────────────────────────


@pytest.mark.asyncio
async def test_add_clarification_force_plan_emits_plan_immediately(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When the user types «хватит», the orchestrator must NOT
    return another AskUser — it must synthesise a plan from
    whatever context it has, using the dedicated PLAN_NOW prompt.
    """

    captured: dict[str, str] = {}

    async def fake_json_chat(*, system, history, user_id, api_key, role="reasoning"):
        captured["system"] = system
        return {
            "phase": "plan",
            "summary": "Auto plan",
            "steps": [
                {"title": "Survey", "description": "scope"},
                {"title": "Synthesise", "description": "wrap"},
            ],
        }

    monkeypatch.setattr(O, "_json_chat", fake_json_chat)

    s = M.ResearchSessionState(session_id="abc", tid=1, question="Q")
    s.clarify.append(M.ClarifyTurn(question="Region?"))
    out = await O.add_clarification(
        session=s,
        user_reply="(stop)",
        user_id="tg:1",
        api_key=None,
        force_plan=True,
    )
    assert isinstance(out, O.PlanReady)
    assert len(out.plan) == 2
    # System prompt should be the plan-now variant, not the
    # question-asking one — quickest visible marker is the absence
    # of the iteration_n placeholder format string.
    assert "STOP asking clarifying questions" in captured["system"]


# ── orchestrator: parse-failure handling ────────────────────────────────────


@pytest.mark.asyncio
async def test_json_chat_retries_once_when_parse_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bug 2026-04-29: kus-reasoning sometimes emits the clarifying
    question as bare text instead of a JSON object, _json_chat used
    to fall through to a 1-step «General research» fallback. Even
    with xgrammar guided JSON the retry path is kept as a belt-and-
    braces recovery against transport corruption — exercise it
    here by faking the underlying LLM call directly."""

    calls: list[list[dict[str, Any]]] = []

    async def fake_call(*, system, history, user_id, api_key, role):
        calls.append(list(history))
        if len(calls) == 1:
            # Naked-text question — no JSON object at all.
            return "Нужно ли оформление по ГОСТ?"
        return '{"phase": "ask", "question": "Нужно ли ГОСТ?"}'

    monkeypatch.setattr(O, "_orchestrator_llm_call", fake_call)

    payload = await O._json_chat(
        system="sys", history=[{"role": "user", "content": "hi"}],
        user_id="tg:1", api_key=None,
    )
    assert payload == {"phase": "ask", "question": "Нужно ли ГОСТ?"}
    assert len(calls) == 2
    # The retry must include the prior assistant turn AND the JSON-only
    # reminder so the model knows what to fix.
    retry_msgs = calls[1]
    assert any("JSON" in (m.get("content") or "") for m in retry_msgs)


@pytest.mark.asyncio
async def test_clarify_raises_when_both_attempts_fail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If the LLM emits non-JSON twice in a row (worst case despite
    xgrammar), the orchestrator must raise ResearchPlanningError
    instead of silently emitting a single-step «General research»
    fallback that the user would approve thinking it was a real
    plan."""

    async def fake_call(*, system, history, user_id, api_key, role):
        return "Это просто текст без JSON."

    monkeypatch.setattr(O, "_orchestrator_llm_call", fake_call)

    s = M.ResearchSessionState(session_id="abc", tid=1, question="Q")
    with pytest.raises(O.ResearchPlanningError):
        await O.start_session(session=s, user_id="tg:1", api_key=None)


def test_orchestrator_schema_accepts_both_shapes() -> None:
    """The permissive guided-JSON schema must accept both ``ask``
    and ``plan`` payloads as the orchestrator emits them — and reject
    the 2026-04-29 failure case (bare string, no object)."""
    import jsonschema

    schema = O._build_orchestrator_schema()
    jsonschema.Draft202012Validator.check_schema(schema)

    ask_payload = {"phase": "ask", "question": "Нужно ли ГОСТ?"}
    jsonschema.validate(ask_payload, schema)

    plan_payload = {
        "phase": "plan",
        "summary": "Russia VPN report",
        "search_anchor": "VPN Россия блокировка",
        "report_title": "VPN в России — техника и право",
        "entities": ["VPN", "Россия", "Russia"],
        "target_pages": 10,
        "target_sources": 30,
        "formatting_meta": None,
        "steps": [
            {"title": "Обзор законодательства", "description": "ФЗ-149, …"},
            {"title": "Технические методы", "description": "DPI, OpenVPN, …"},
        ],
    }
    jsonschema.validate(plan_payload, schema)

    # Reject obvious bad shapes.
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"phase": "weird"}, schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate("just a string", schema)


@pytest.mark.asyncio
async def test_plan_path_raises_when_steps_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When the LLM returns valid JSON but with no usable steps, the
    orchestrator must raise instead of falling back to a single-step
    «General research» plan."""

    async def fake_json_chat(*, system, history, user_id, api_key, role="reasoning"):
        return {"phase": "plan", "summary": "Empty plan", "steps": []}

    monkeypatch.setattr(O, "_json_chat", fake_json_chat)

    s = M.ResearchSessionState(session_id="abc", tid=1, question="Q")
    with pytest.raises(O.ResearchPlanningError):
        await O.add_clarification(
            session=s, user_reply="x", user_id="tg:1", api_key=None,
            force_plan=True,
        )


# ── orchestrator: execute_plan resume + checkpoints ─────────────────────────


@pytest.mark.asyncio
async def test_execute_plan_skips_done_steps_and_emits_checkpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A plan with one already-done step must skip on resume and
    emit a MaterialsCheckpoint after each step (skipped or fresh)."""

    s = M.ResearchSessionState(
        session_id="abc",
        tid=1,
        question="Q",
        plan=[
            M.PlanStep(title="A", status="done"),
            M.PlanStep(title="B", status="pending"),
        ],
    )

    async def fake_step(*, session, step, step_idx, **_):
        yield O._StepResult(findings={
            "step_idx": step_idx,
            "title": step.title,
            "summary": "did it",
            "sources": [],
            "confidence": "low",
            "sources_found": 0,
            "sources_fetched": 0,
            "fetched": [],
        })

    monkeypatch.setattr(O, "_execute_step_with_tools", fake_step)

    cancel = asyncio.Event()
    events: list = []
    async for ev in O.execute_plan(
        session=s,
        user_id="tg:1",
        api_key=None,
        redis=None,
        cancel_event=cancel,
        plan="pro",
        initial_materials=[{"step_idx": 1, "fake": "yes"}],
    ):
        events.append(ev)

    # We must have at least one MaterialsCheckpoint and exactly one
    # ExecutionDone with 2 materials (1 carried over + 1 freshly added).
    checkpoints = [e for e in events if isinstance(e, O.MaterialsCheckpoint)]
    done = [e for e in events if isinstance(e, O.ExecutionDone)]
    assert len(checkpoints) >= 1
    assert len(done) == 1
    assert len(done[0].materials) == 2


@pytest.mark.asyncio
async def test_execute_plan_cancellation_breaks_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s = M.ResearchSessionState(
        session_id="abc",
        tid=1,
        question="Q",
        plan=[
            M.PlanStep(title="A", status="pending"),
            M.PlanStep(title="B", status="pending"),
        ],
    )

    async def fake_step(*, session, step, step_idx, **_):
        return {
            "summary": "x",
            "sources": [],
            "sources_found": 0,
            "sources_fetched": 0,
            "fetched": [],
        }

    monkeypatch.setattr(O, "_execute_step_with_tools", fake_step)

    cancel = asyncio.Event()
    cancel.set()
    materials_emitted = []
    done_error = None
    async for ev in O.execute_plan(
        session=s,
        user_id="tg:1",
        api_key=None,
        redis=None,
        cancel_event=cancel,
        plan="pro",
    ):
        if isinstance(ev, O.ExecutionDone):
            done_error = ev.error
            materials_emitted = ev.materials
    assert done_error == "cancelled"
    assert s.state == M.CANCELLED


# ── temp.py: tag/folder helpers ────────────────────────────────────────────


def test_temp_tag_format_is_stable() -> None:
    from kycai.research.temp import cloud_temp_folder, temp_tag

    assert temp_tag("abc-123") == "temp:research:abc-123"
    assert cloud_temp_folder("abc-123") == "_temp/research/abc-123"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
