"""Dataclasses + state-machine constants for the ``/research`` workflow.

These are the in-memory shapes shared between the orchestrator and
the Telegram FSM handler. The persistent shapes live in the
``research_sessions`` Postgres table (see migration 0019) and a
24 h-TTL Redis key (see ``RESEARCH_SESSION_REDIS_KEY``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Final


# --- state machine ---------------------------------------------------------


CLARIFYING: Final[str] = "clarifying"
AWAITING_PLAN_APPROVAL: Final[str] = "awaiting_plan_approval"
AWAITING_PLAN_EDIT: Final[str] = "awaiting_plan_edit"
EXECUTING: Final[str] = "executing"
AWAITING_FORMAT: Final[str] = "awaiting_format"
DELIVERING: Final[str] = "delivering"
COMPLETED: Final[str] = "completed"
CANCELLED: Final[str] = "cancelled"
FAILED: Final[str] = "failed"


# --- caps ------------------------------------------------------------------


MAX_CLARIFY_ROUNDS: Final[int] = 15
SESSION_TTL_SECONDS: Final[int] = 24 * 60 * 60     # 24 h
MAX_PLAN_STEPS: Final[int] = 12
MAX_SOURCES_PER_STEP: Final[int] = 8


# --- redis key shape -------------------------------------------------------


def session_key(tid: int) -> str:
    """Per-user FSM key. We store one in-flight session per user —
    starting a new ``/research`` while the previous is still alive
    requires an explicit ``/cancel`` first."""
    return f"kycai:research:session:tg:{tid}"


def quota_key(tid: int, year_month: str) -> str:
    """Monthly run counter. *year_month* is ``YYYY-MM``."""
    return f"kycai:research:quota:tg:{tid}:{year_month}"


# --- dataclasses -----------------------------------------------------------


@dataclass
class ClarifyTurn:
    """One Q-from-bot / A-from-user round in the clarification phase."""

    question: str
    answer: str | None = None


@dataclass
class PlanStep:
    """Single step in the user-approved research plan."""

    title: str
    description: str = ""
    # ``status`` lifecycle: ``pending`` → ``running`` → ``done`` /
    # ``failed``. The Telegram editor surfaces these as the user-
    # visible progress markers.
    status: str = "pending"
    sources_found: int = 0
    sources_fetched: int = 0
    notes_saved: int = 0
    output_summary: str = ""


@dataclass
class ResearchSessionState:
    """In-memory mirror of the FSM session — what we cache in Redis,
    not the durable DB row."""

    session_id: str          # UUID, mirrors research_sessions.id
    tid: int
    question: str
    state: str = CLARIFYING
    clarify: list[ClarifyTurn] = field(default_factory=list)
    plan: list[PlanStep] = field(default_factory=list)
    # Phase F.7 — LLM-cleaned topic keywords used as the prefix for
    # every per-step ``web_search`` query. Falls back to ``question``
    # if the model didn't supply one. Necessary because raw user
    # input («Работа Канта в Кеннигсберге») leads with the noise
    # word «Работа» which dominates SEO ranking and makes the
    # search engine return job-board spam.
    search_anchor: str = ""
    # Phase B research-deep-overhaul — proper-noun topic ENTITIES the
    # LLM extracted at plan-time. Used by the source-filter pipeline
    # in kycai.research.filters to drop irrelevant hits and rerank
    # academic / on-topic ones to the top. Distinct from
    # ``search_anchor`` — the anchor is a search-query prefix; entities
    # are a verification list (every kept source MUST mention at
    # least one). Empty list disables the gate.
    entities: list[str] = field(default_factory=list)
    # Phase 4 of research-deep-overhaul (P2/P3) — target report
    # length in pages. Asked explicitly during clarify and used by
    # synthesise_v2 as a direct length target. ~350 words/page is
    # the assumed conversion. None = «not asked yet»; default 15
    # applied at synth time when the model didn't ask before plan.
    target_pages: int | None = None
    # Phase 4 (P7) — polished canonical report title. The clarify
    # model emits this alongside the plan: the raw user question
    # cleaned for casing / typos / noise words («Работа Канта в
    # Кеннигсберге» → «Иммануил Кант в Кёнигсберге»), without
    # inventing new scope. Used as the delivery filename and as the
    # caption on the file message. Falls back to ``question[:80]``
    # when the model didn't supply one.
    report_title: str = ""
    # Phase 4 (P5) — target TOTAL number of sources for the whole
    # report. Asked explicitly during clarify so the user can dial
    # «не больше 20» or «как можно больше». None = not asked yet;
    # default 30 applied at execute time when the model didn't ask.
    # Per-step cap is computed as ``ceil(target_sources / len(plan))``
    # at execute time, then floored at 2 / capped at MAX_SOURCES_PER_STEP.
    target_sources: int | None = None
    # Phase 4 (P6) — ГОСТ-formatting metadata. None = the user did
    # not request ГОСТ formatting. Otherwise a dict with optional
    # string fields the user supplied during clarify:
    #   work_type   — «НИР» / «курсовая» / «дипломная» / «реферат» / «эссе»
    #   institution — full name of the educational institution
    #   department  — chair / faculty
    #   author      — student / researcher full name
    #   supervisor  — научный руководитель ФИО + степень
    #   city        — city of submission
    #   year        — year of submission
    #   topic_full  — full work title (часто отличается от исходного запроса)
    #   udk         — УДК code if applicable
    # Synthesise_v2 renders a title-page block from these and
    # switches the body structure / bibliography to ГОСТ-7.32-2017
    # + ГОСТ-Р-7.0.100-2018 + ГОСТ-7.82-2001 layout.
    formatting_meta: dict | None = None
    delivery_format: str | None = None
    error: str | None = None
    cancelled: bool = False

    @property
    def clarify_iterations(self) -> int:
        return len(self.clarify)

    def to_dict(self) -> dict:
        return {
            "session_id": self.session_id,
            "tid": self.tid,
            "question": self.question,
            "state": self.state,
            "clarify": [
                {"question": t.question, "answer": t.answer} for t in self.clarify
            ],
            "plan": [
                {
                    "title": s.title,
                    "description": s.description,
                    "status": s.status,
                    "sources_found": s.sources_found,
                    "sources_fetched": s.sources_fetched,
                    "notes_saved": s.notes_saved,
                    "output_summary": s.output_summary,
                }
                for s in self.plan
            ],
            "delivery_format": self.delivery_format,
            "error": self.error,
            "cancelled": self.cancelled,
            "search_anchor": self.search_anchor,
            "entities": list(self.entities),
            "target_pages": self.target_pages,
            "target_sources": self.target_sources,
            "formatting_meta": self.formatting_meta,
            "report_title": self.report_title,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "ResearchSessionState":
        s = cls(
            session_id=data["session_id"],
            tid=data["tid"],
            question=data["question"],
            state=data.get("state", CLARIFYING),
            delivery_format=data.get("delivery_format"),
            error=data.get("error"),
            cancelled=data.get("cancelled", False),
            search_anchor=data.get("search_anchor", ""),
            entities=list(data.get("entities", []) or []),
            target_pages=data.get("target_pages"),
            target_sources=data.get("target_sources"),
            formatting_meta=data.get("formatting_meta"),
            report_title=data.get("report_title", ""),
        )
        s.clarify = [
            ClarifyTurn(t["question"], t.get("answer"))
            for t in data.get("clarify", [])
        ]
        s.plan = [
            PlanStep(
                title=p["title"],
                description=p.get("description", ""),
                status=p.get("status", "pending"),
                sources_found=p.get("sources_found", 0),
                sources_fetched=p.get("sources_fetched", 0),
                notes_saved=p.get("notes_saved", 0),
                output_summary=p.get("output_summary", ""),
            )
            for p in data.get("plan", [])
        ]
        return s


__all__ = [
    "CLARIFYING", "AWAITING_PLAN_APPROVAL", "AWAITING_PLAN_EDIT",
    "EXECUTING", "AWAITING_FORMAT", "DELIVERING", "COMPLETED",
    "CANCELLED", "FAILED",
    "MAX_CLARIFY_ROUNDS", "SESSION_TTL_SECONDS",
    "MAX_PLAN_STEPS", "MAX_SOURCES_PER_STEP",
    "ClarifyTurn", "PlanStep", "ResearchSessionState",
    "session_key", "quota_key",
]
