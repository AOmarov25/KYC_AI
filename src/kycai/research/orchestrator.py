"""Orchestrator for ``/research`` — the multi-phase workflow.

Phase 14 (2026-04-25). Five public entry points the Telegram FSM
invokes; each is async and returns one of the
:class:`OrchestratorReply` shapes so the handler can decide what to
render next:

* :func:`start_session` — first turn. Decompose the question, return
  either a clarification ``ASK_USER`` or a draft plan ``PLAN_READY``.
* :func:`add_clarification` — user answered a clarify question.
  Loops until the model says ``PLAN_READY`` or we hit
  :data:`models.MAX_CLARIFY_ROUNDS` (then we force-finalise the plan
  with whatever context we've got).
* :func:`replace_plan` — user clicked "Edit", typed a free-form plan;
  we coerce it into ``list[PlanStep]``.
* :func:`execute_plan` — runs each step. Yields progress events the
  handler streams into the live message bubble.
* :func:`deliver_report` — assembles the final report in *fmt* and
  cleans up temp scratch.

Internally the orchestrator talks to the reasoning model with strict
JSON-only system prompts. We don't use OpenAI's structured-output
tool — Qwen reliably follows ``Respond ONLY with a JSON object``
instructions and avoiding tool calls keeps the latency lower for
these short orchestration turns.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import structlog

from kycai.config.settings import get_settings
from kycai.llm.lite_client import (
    _extra_body_with_user,
    _resolve_client,
    handle_streaming,
)
from kycai.llm.sampling import SAMPLING
from kycai.research import models as M
from kycai.research import filters as _F
from kycai.tools.search import web_fetch, web_search, web_search_research

log = structlog.get_logger(__name__)


class ResearchPlanningError(RuntimeError):
    """Raised when the orchestrator cannot produce a usable
    clarify question or plan from the LLM response.

    The Telegram caller catches this and shows the user a "сбой
    при формировании плана" message instead of silently delivering
    a single-step «General research» fallback that pretends to be
    a real plan."""


# --- reply shapes ----------------------------------------------------------


@dataclass
class AskUser:
    """Bot needs to ask the user a clarification question."""

    question: str
    iteration: int   # 1-indexed; ``MAX_CLARIFY_ROUNDS`` is the cap


@dataclass
class PlanReady:
    """Bot has a draft plan; render it and ask for approval."""

    plan: list[M.PlanStep]
    summary: str
    iterations_used: int


@dataclass
class ProgressEvent:
    """Yielded during :func:`execute_plan` so the handler can update
    the live message bubble. ``message`` is a single short line."""

    message: str
    step_index: int = -1
    step_status: str = ""


@dataclass
class ExecutionDone:
    """Yielded at the end of :func:`execute_plan` with the
    accumulated source notes; the handler then asks for delivery
    format."""

    materials: list[dict[str, Any]]
    error: str | None = None


@dataclass
class SourceCandidate:
    """One web_search hit, surfaced to the user for verification
    before the orchestrator commits to fetching it. Cheap to
    produce (search-only — no full-page download) so the user can
    veto irrelevant or paywalled domains up front."""

    step_idx: int           # 1-based — which plan step this serves
    step_title: str
    url: str
    title: str
    snippet: str = ""


@dataclass
class _StepResult:
    """Internal sentinel yielded by ``_execute_step_with_tools`` to
    hand back the finding dict at the end of an otherwise-progress
    stream. Not exported."""

    findings: dict[str, Any]


@dataclass
class MaterialsCheckpoint:
    """Emitted after every step (skipped or freshly run) so the
    handler can persist ``materials`` to Redis. Lets the bot resume
    a research session after a restart without re-running the steps
    that already finished."""

    materials: list[dict[str, Any]]
    step_index: int     # 0-indexed, this is the step we just completed


# --- prompts ---------------------------------------------------------------


_CLARIFY_SYSTEM = (
    "You are a research-assistant orchestrator running on behalf of "
    "a paying user.\n"
    "Your job RIGHT NOW is to *understand the question fully* by "
    "interviewing the user. The bar is HIGH: a thorough multi-round "
    "interview almost always produces a sharper plan than a fast "
    "one. WHEN IN DOUBT, ASK — never default to emitting a plan to "
    "save the user time. They invoked /research precisely because "
    "they want depth.\n\n"
    "LANGUAGE — HARD RULE (highest priority, overrides everything "
    "below): the user's question is the language indicator. If the "
    "user wrote in Russian (Cyrillic letters), EVERY field of your "
    "JSON output MUST be 100% Russian — no English words, no Latin "
    "phrases, no «professor», «academic», «retirement» mid-sentence. "
    "Examples of FORBIDDEN mixing in a Russian session: «When I "
    "hear...», «his time as a **university professor**», «span of "
    "his life». INSTEAD write «Когда я слышу», «его время в "
    "качестве профессора», «период его жизни». If you find yourself "
    "typing an English word, stop and translate it. Same rule "
    "mirror for English sessions — no Russian.\n\n"
    "INTERVIEW CHECKLIST — eleven dimensions to cover before the "
    "plan. If ANY of these is unspecified or even mildly ambiguous, "
    "ASK about it:\n"
    "  1. **Scope / angle** — which facet of the topic? (biography, "
    "philosophy, science, teaching, influence, comparison with X, "
    "specific period, …)\n"
    "  2. **Depth** — quick overview, deep academic survey, or "
    "investigative dive?\n"
    "  3. **Format & length** — bullet summary, multi-page report, "
    "essay, comparison table, timeline, FAQ?\n"
    "  4. **Audience / purpose** — for self-study, a class, a blog "
    "post, a decision, a debate?\n"
    "  5. **Time horizon** — historical only, modern reception, "
    "specific dates / centuries / events?\n"
    "  6. **Sources & evidence** — primary texts, secondary "
    "scholarship, popular sources OK, peer-reviewed only? Specific "
    "languages of sources?\n"
    "  7. **Tone / style** — neutral encyclopaedic, critical "
    "analytical, narrative, informal?\n"
    "  8. **Constraints / what to skip** — exclude hagiography, no "
    "speculation, avoid X subtopic, focus only on Y?\n"
    "  9. **Target length in pages** — explicit number (e.g. «5», "
    "«15», «25»). This drives the synthesis word budget directly. "
    "ASK this immediately BEFORE asking dimension 10, unless the "
    "user already specified a number in their original request or "
    "in an earlier answer. If the user says «не знаю», «как "
    "обычно», «default» — record 15. If they pick something above "
    "50 — confirm once, then accept.\n"
    "  10. **Target number of sources** — total sources for the "
    "WHOLE report (e.g. «20», «30», «60», «как можно больше»). "
    "ASK this immediately before dimension 11. If the user says "
    "«не знаю», «default», «как обычно» — record 30. If they say "
    "«как можно больше» / «максимум» — record 80. Sub-15 sources "
    "only on user's explicit request. Confirm once for values "
    ">80 then accept. This dimension determines how wide the "
    "source net casts per plan step.\n"
    "  11. **ГОСТ-оформление и метаданные** — does the user need "
    "the report formatted to Russian academic standards (ГОСТ "
    "7.32-2017 для структуры, ГОСТ Р 7.0.100-2018 / 7.82-2001 / "
    "7.1-2003 для библиографии)? Trigger words: «ГОСТ», «по "
    "стандарту», «курсовая», «дипломная», «диссертация», «НИР», "
    "«реферат». ASK this LAST, immediately before emitting the "
    "plan. Workflow:\n"
    "    a) FIRST round: ask «Нужно ли оформление по ГОСТ "
    "(7.32-2017, 7.0.100-2018, 7.82-2001, 7.1-2003)? Если да — "
    "тип работы (НИР / курсовая / дипломная / реферат / "
    "другое)?»\n"
    "    b) If user says «нет» / «не нужно» / «обычный отчёт» — "
    "set formatting_meta to null and skip to plan.\n"
    "    c) If user wants ГОСТ — collect (in subsequent rounds, "
    "ONE field per round, but you may bundle related fields if "
    "the user is responsive): полное название работы (тема), "
    "учреждение (вуз / организация), кафедра / факультет, ФИО "
    "автора, ФИО и степень научного руководителя, город, год, "
    "УДК (если применимо). NOT all fields are mandatory — accept "
    "«пропустить» / «не нужно» on any individual field; the "
    "renderer leaves placeholders for missing data.\n"
    "    d) Stop asking when the user says «достаточно» / «всё, "
    "что есть» or you've collected at minimum work_type + author "
    "+ institution + topic_full.\n\n"
    "Workflow:\n"
    "1. **Aim to ask at least 3 clarifying questions before "
    "proposing a plan.** Each round = ONE focused question (UX "
    "constraint — the user answers one at a time). Pick the "
    "highest-value unknown from the checklist, ask it, then on the "
    "next round pick the next gap. Continue until either (a) you've "
    "covered the meaningful checklist items, OR (b) the user "
    "explicitly asks to stop / pushes back («хватит», «давай "
    "план»).\n"
    "2. ONLY skip clarification entirely if the original request "
    "ALREADY explicitly pins down at minimum scope (1), depth (2), "
    "and format (3). A bare topic like «Работа Канта в Кёнигсберге» "
    "is missing all eight — DEFINITELY interview.\n"
    "3. After the interview is done (or the user said stop), "
    "propose a 3-12 step plan tailored to what you've learned. "
    "Each step is a distinct deliverable.\n\n"
    "Hard rules:\n"
    "* You have asked {iteration_n} of {iteration_cap} clarification "
    "rounds. After the cap you MUST emit a plan.\n"
    "* Don't repeat the same dimension twice — track what's been "
    "answered.\n"
    "* Output is JSON ONLY. No prose around it. No backticks.\n"
    "* Plan length aim: 8-12 steps for thorough multi-aspect topics, "
    "5-7 for narrow ones. Default to the higher end when in doubt — "
    "the user picked /research because they want depth.\n"
    "* Choose ONE of these shapes:\n"
    "  {{\"phase\": \"ask\", \"question\": \"<your question, in the "
    "user's language>\"}}\n"
    "  {{\"phase\": \"plan\", \"summary\": \"<one-sentence summary "
    "of the research scope, in the user's language>\", "
    "\"search_anchor\": \"<2-5 SEARCH KEYWORDS in canonical "
    "form>\", "
    "\"entities\": [\"<proper-noun entity 1>\", \"<entity 2>\", "
    "...], "
    "\"report_title\": \"<polished canonical title for the report "
    "in the user's language. POLISH the user's original question: "
    "fix typos («Кеннигсберг» → «Кёнигсберг»), capitalize proper "
    "nouns («кант» → «Кант»), drop noise words («Работа», «Тема»), "
    "expand short forms («Кант» → «Иммануил Кант» when natural). "
    "DO NOT invent scope or add aspects the user didn't request. "
    "5-15 words. Used as the report's filename and caption. "
    "REQUIRED in every plan>, "
    "\"target_pages\": <integer 1-100 — the page count the user "
    "asked for or 15 if they said «не знаю» / «по умолчанию»; "
    "REQUIRED before phase=plan, ask for it if not yet covered>, "
    "\"target_sources\": <integer 5-150 — total source count the "
    "user asked for; 30 if they said «не знаю» / «default», 80 "
    "if they said «как можно больше» / «максимум»; REQUIRED "
    "before phase=plan, ask for it if not yet covered>, "
    "\"formatting_meta\": <one of: null (no ГОСТ formatting "
    "required) OR an object {{\"work_type\": \"<НИР / курсовая "
    "/ дипломная / реферат / эссе / …>\", \"institution\": "
    "\"<full name or null>\", \"department\": \"<chair / faculty "
    "or null>\", \"author\": \"<full name or null>\", "
    "\"supervisor\": \"<ФИО + degree or null>\", \"city\": "
    "\"<city or null>\", \"year\": \"<year or null>\", "
    "\"topic_full\": \"<full work title or null>\", \"udk\": "
    "\"<УДК or null>\"}} — REQUIRED before phase=plan, must be "
    "explicitly null when no ГОСТ requested>, "
    "\"steps\": [{{\"title\": \"<title in user's language>\", "
    "\"description\": \"<what this step delivers, in user's "
    "language>\"}}, ...]}}\n"
    "\n"
    "entities RULES (Phase B research-deep-overhaul — every fetched "
    "source MUST mention at least one of these or it is dropped):\n"
    "  • 3-8 proper-noun entities — people, places, works, "
    "organisations, technical terms — that uniquely identify the "
    "topic.\n"
    "  • Provide both Russian and English forms when both exist "
    "(e.g. «Иммануил Кант», «Immanuel Kant», «Кёнигсберг», "
    "«Königsberg») — the source filter is translit-aware but only "
    "for a curated list; out-of-list entities should be supplied in "
    "both scripts when relevant.\n"
    "  • Skip generic words like «работа», «история», «about», "
    "«overview» — those don't narrow anything.\n"
    "\n"
    "search_anchor RULES (critical — wrong keywords mean garbage "
    "sources):\n"
    "  • Pull the proper-noun TOPIC ENTITIES from the user's "
    "original question. For «Работа Канта в Кеннигсберге» that's "
    "«Иммануил Кант Кёнигсберг» — DROP the noise word «Работа» "
    "(which means «job» to a search engine), FIX user typos "
    "(«Кеннигсберг» → «Кёнигсберг»), expand short forms («Кант» → "
    "«Иммануил Кант»).\n"
    "  • Use the canonical form most likely to appear on Wikipedia / "
    "scholarly sources — usually the most common spelling, not the "
    "user's literal phrasing.\n"
    "  • 2-5 words. No verbs, no question words, no prepositions. "
    "Just the entity / domain keywords that uniquely identify the "
    "topic.\n"
)

# Used when the user said «хватит / stop» — we tell the model to
# emit a plan immediately, no more clarifying questions, regardless
# of how much context it thinks is missing.
_PLAN_NOW_SYSTEM = (
    "You are a research-assistant orchestrator. The user has asked "
    "you to STOP asking clarifying questions and propose a plan with "
    "whatever context you have.\n\n"
    "LANGUAGE — HARD RULE: write the summary, step titles, and step "
    "descriptions in the user's language (Russian if they wrote in "
    "Cyrillic, English otherwise).\n\n"
    "Output is JSON ONLY (no prose, no backticks):\n"
    "  {{\"phase\": \"plan\", \"summary\": \"<one-sentence summary "
    "in user's language>\", "
    "\"search_anchor\": \"<2-5 SEARCH KEYWORDS in canonical "
    "form — proper-noun entities, no verbs, no noise words like "
    "«Работа» / «about» / «история»>\", "
    "\"entities\": [\"<3-8 proper-noun topic entities, in BOTH "
    "Russian and English when both exist, no generic words>\"], "
    "\"report_title\": \"<polished canonical title — fix typos / "
    "casing / drop noise words from user's question; 5-15 words; "
    "do NOT invent scope; REQUIRED>, "
    "\"target_pages\": <integer 1-100 — derive from clarify history "
    "if mentioned, else 15>, "
    "\"target_sources\": <integer 5-150 — derive from clarify "
    "history if mentioned, else 30>, "
    "\"formatting_meta\": <null if no ГОСТ requested in clarify "
    "history; otherwise the same object shape as the clarify "
    "schema with whatever fields were collected (missing ones "
    "as null)>, "
    "\"steps\": [{{\"title\": \"<title in user's language>\", "
    "\"description\": \"<what this step delivers, in user's "
    "language>\"}}, ...]}}\n"
    "Plan length: 5-12 steps, default to 8-10 for thorough topics. "
    "Be specific — assume reasonable defaults for any details the "
    "user didn't supply.\n"
)

_EXECUTE_STEP_SYSTEM = (
    "You are executing one step of a research plan.\n"
    "Step {idx}/{total}: {title}\n"
    "Description: {description}\n\n"
    "Tools available: ``web_search`` (returns list of URLs + "
    "snippets), ``web_fetch`` (returns full page content). The "
    "user's question and surrounding plan are in the conversation "
    "history.\n"
    "Your job: produce a CONCISE textual finding for this step "
    "(facts, numbers, or a brief synthesis from the sources you "
    "read). Cite the URLs you actually used.\n"
    "Output is JSON ONLY:\n"
    "  {{\"summary\": \"<the finding text>\", "
    "\"sources\": [\"https://...\", ...], "
    "\"confidence\": \"high\"|\"medium\"|\"low\"}}\n"
)

_SYNTHESIS_SYSTEM = (
    "You are writing the final DEEP-RESEARCH report for the user. "
    "Think ChatGPT Deep Research, Perplexity Pro reports, or a "
    "scholarly survey article — not a Wikipedia stub. The user "
    "invoked /research because they want a thorough, multi-page, "
    "evidence-rich document.\n\n"
    "LANGUAGE — HARD RULE: write the entire report in the user's "
    "language (Russian if they wrote in Cyrillic, English "
    "otherwise). No mid-sentence English phrases in a Russian "
    "report. Translate every Latin term you'd otherwise drop in.\n\n"
    "INPUT below contains:\n"
    "  * The original question.\n"
    "  * The executed plan (for your own structure reference).\n"
    "  * For every step — a short summary AND the raw text excerpts "
    "of every source that was actually fetched. Use those raw "
    "excerpts as your primary evidence; quote and paraphrase from "
    "them, don't make claims you can't ground in them.\n\n"
    "TARGET LENGTH: 5 000 – 15 000 words depending on topic depth. "
    "Aim for the upper end on multi-aspect questions. Do NOT be "
    "terse. Develop each thematic section with concrete facts, "
    "dates, names, quotations, comparisons, and historiographical "
    "nuance. Write paragraphs, not bullet stubs.\n\n"
    "STRUCTURE (Markdown):\n"
    "  # <document title — descriptive, not generic>\n\n"
    "  ## Краткий ответ\n"
    "  3-6 sentence executive summary that answers the question "
    "directly.\n\n"
    "  ## Введение\n"
    "  1-3 paragraphs framing the topic, why it matters, what's "
    "covered.\n\n"
    "  ## <Thematic section 1> ... ## <Thematic section N>\n"
    "  6-12 thematic sections (NOT one per plan step — re-organise "
    "by theme/period/argument). Each section: 400-1500 words. "
    "Use ### sub-headings where useful. Cite inline as "
    "[domain.com](full-url). When two sources disagree, present "
    "both and note the disagreement explicitly.\n\n"
    "  ## Выводы\n"
    "  Synthesise the implications, open questions, what the "
    "evidence does and doesn't establish.\n\n"
    "  ## Источники\n"
    "  Numbered list of every URL you cited, each with a short "
    "annotation of what it contributed.\n\n"
    "Be specific — names, years, page references when known. "
    "NEVER mention plan-step numbers, the LLM workflow, or that "
    "you're an AI. Write as a domain author who's done the "
    "research.\n"
)


# --- helpers ---------------------------------------------------------------


_JSON_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL)


def _strip_json_fence(text: str) -> str:
    """Some Qwen variants still wrap JSON in fences despite the rule —
    peel the fence if present."""
    m = _JSON_FENCE_RE.match(text or "")
    return m.group(1) if m else (text or "").strip()


def _parse_json_payload(raw: str) -> dict[str, Any] | None:
    """Best-effort JSON-from-LLM extraction. Returns ``None`` if every
    strategy fails."""
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass
    # Fallback 1 — extract a balanced {…} block.
    m = re.search(r"\{[\s\S]*\}", raw)
    if m:
        try:
            return json.loads(m.group(0))
        except json.JSONDecodeError:
            pass
    # Fallback 2 — repair a truncated payload by closing dangling
    # arrays / objects and stripping a trailing comma.
    repaired = _try_repair_truncated_json(raw)
    if repaired is not None:
        log.info("research.orchestrator.json_repaired", raw_len=len(raw))
        return repaired
    return None


_RETRY_REMINDER = (
    "Твой предыдущий ответ не был валидным JSON. Ответь ОДНИМ "
    "JSON-объектом строго по схеме из system-промпта (phase=\"ask\" "
    "или phase=\"plan\"). Никакого текста до или после, никаких ``` "
    "фенсов, никаких комментариев."
)

_ORCH_SCHEMA_NAME = "kycai_research_orchestrator_response"


def _build_orchestrator_schema() -> dict[str, Any]:
    """Permissive JSON schema covering both response shapes (``ask`` /
    ``plan``). xgrammar enforces structure (object + ``phase`` enum +
    typed fields), the orchestrator's caller still validates the
    conditional invariants (e.g. ``ask`` needs ``question``,
    ``plan`` needs ``steps``).

    We don't use ``oneOf`` discriminated by ``phase`` because the
    orchestrator's two shapes share many fields (the ``plan`` shape
    inherits everything ``ask`` carries plus more), and a single
    permissive schema is enough to prevent the actual failure mode
    we hit in production: the model emitting bare text instead of
    a JSON object."""
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["phase"],
        "properties": {
            "phase": {"type": "string", "enum": ["ask", "plan"]},
            "question": {"type": ["string", "null"], "maxLength": 2000},
            "summary": {"type": ["string", "null"], "maxLength": 1000},
            "search_anchor": {
                "type": ["string", "null"],
                "maxLength": 400,
            },
            "report_title": {
                "type": ["string", "null"],
                "maxLength": 400,
            },
            "entities": {
                "type": ["array", "null"],
                "maxItems": 12,
                "items": {"type": "string", "maxLength": 200},
            },
            "target_pages": {
                "type": ["integer", "null"],
                "minimum": 1,
                "maximum": 200,
            },
            "target_sources": {
                "type": ["integer", "null"],
                "minimum": 1,
                "maximum": 200,
            },
            "formatting_meta": {
                "type": ["object", "null"],
                "additionalProperties": True,
            },
            "steps": {
                "type": ["array", "null"],
                "maxItems": 20,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["title"],
                    "properties": {
                        "title": {"type": "string", "maxLength": 300},
                        "description": {
                            "type": "string",
                            "maxLength": 2000,
                        },
                    },
                },
            },
        },
    }


async def _orchestrator_llm_call(
    *,
    system: str,
    history: list[dict[str, Any]],
    user_id: str,
    api_key: str | None,
    role: str,
) -> str:
    """One non-streaming call to the orchestrator LLM with
    ``response_format=json_schema`` so xgrammar physically prevents
    the model from emitting bare text instead of a JSON object.
    Returns the raw content string (still passed through
    :func:`_strip_json_fence` defensively in case xgrammar lets a
    fence through on edge models)."""
    kwargs = SAMPLING.by_role(role).to_openai_kwargs()
    kwargs["extra_body"] = _extra_body_with_user(user_id, kwargs.get("extra_body"))
    kwargs["response_format"] = {
        "type": "json_schema",
        "json_schema": {
            "name": _ORCH_SCHEMA_NAME,
            "schema": _build_orchestrator_schema(),
            "strict": True,
        },
    }
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system},
        *history,
    ]
    client, _ = _resolve_client(api_key)
    resp = await client.chat.completions.create(
        messages=messages,
        user=user_id or "",
        **kwargs,
    )
    raw = (resp.choices[0].message.content or "").strip()
    return _strip_json_fence(raw)


async def _json_chat(
    *,
    system: str,
    history: list[dict[str, Any]],
    user_id: str,
    api_key: str | None,
    role: str = "research_orchestrator",
) -> dict[str, Any]:
    """Call the LLM and parse a JSON response.

    Default role is ``research_orchestrator`` (kus-reasoning,
    ``enable_thinking=False``, ``max_tokens=24576``). The call uses
    ``response_format=json_schema`` so xgrammar enforces a JSON
    object with the orchestrator's permissive shape; if the
    structurally-valid payload still fails to parse (xgrammar bug,
    transport corruption) we make ONE retry with a stricter
    "JSON ONLY" reminder. If even the retry is unparseable we
    surface ``{"phase": "error"}`` so the caller raises
    :class:`ResearchPlanningError` rather than silently degrading
    to a useless single-step plan.
    """
    if not history or history[-1].get("role") != "user":
        raise ValueError("_json_chat: history must end with a user turn")

    raw = await _orchestrator_llm_call(
        system=system,
        history=history,
        user_id=user_id,
        api_key=api_key,
        role=role,
    )
    parsed = _parse_json_payload(raw)
    if parsed is not None:
        return parsed

    log.warning(
        "research.orchestrator.json_parse_failed",
        raw_len=len(raw),
        raw_head=raw[:240],
        raw_tail=raw[-240:] if len(raw) > 240 else "",
        will_retry=True,
    )
    retry_history: list[dict[str, Any]] = [
        *history,
        {"role": "assistant", "content": raw[:1500]},
        {"role": "user", "content": _RETRY_REMINDER},
    ]
    raw2 = await _orchestrator_llm_call(
        system=system,
        history=retry_history,
        user_id=user_id,
        api_key=api_key,
        role=role,
    )
    parsed2 = _parse_json_payload(raw2)
    if parsed2 is not None:
        log.info(
            "research.orchestrator.json_recovered_on_retry",
            raw_len=len(raw2),
        )
        return parsed2

    log.warning(
        "research.orchestrator.json_parse_failed",
        raw_len=len(raw2),
        raw_head=raw2[:240],
        raw_tail=raw2[-240:] if len(raw2) > 240 else "",
        will_retry=False,
    )
    return {"phase": "error", "raw": raw2[:200]}


def _try_repair_truncated_json(raw: str) -> dict[str, Any] | None:
    """Best-effort recovery for a truncated LLM JSON payload.

    Strategy: walk the string forward with a brace stack and track
    the most recent "safe trim point" — a position at which the
    prefix up to that point is a structurally complete sequence of
    JSON elements. Safe points appear:
      * right before a top-level (depth 1) comma — the prefix is a
        complete sequence of ``key:value`` pairs;
      * right after a closing ``}`` or ``]`` at depth ≤ array_depth
        — the prefix is a complete sequence of array elements;
      * right before a comma inside the most recent open array.

    On encountering truncation (running out of input mid-token /
    mid-string), we trim the input to the last safe point, strip
    any dangling comma, then close every still-open ``[`` / ``{``
    in stack order. ``json.loads`` then either succeeds (best case)
    or we return None to fall through.

    Returns the parsed dict on success, ``None`` otherwise. We only
    apply this to outputs starting with ``{``; arbitrary text-with-
    JSON-mixed-in is the regex fallback's job, not this one."""
    s = raw.strip()
    if not s.startswith("{"):
        return None
    stack: list[str] = []
    in_str = False
    esc = False
    # Safe trim point — the largest index ``j`` such that ``s[:j]``
    # plus the closers for the current ``stack`` is parseable JSON.
    last_safe = 0  # «just after the opening { », nothing complete yet
    for i, ch in enumerate(s):
        if esc:
            esc = False
            continue
        if in_str:
            if ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
            continue
        if ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]":
            if not stack or stack[-1] != ch:
                return None
            stack.pop()
            # We just closed an element; everything up to and
            # including this closer is structurally complete.
            last_safe = i + 1
        elif ch == ",":
            # Comma at any depth — prefix up to (but excluding) the
            # comma is a complete sequence of elements at this level.
            last_safe = i
    # Trim and close.
    head = s[:last_safe].rstrip()
    while head.endswith(","):
        head = head[:-1].rstrip()
    # Reconstruct stack at last_safe by walking the trimmed prefix.
    trim_stack: list[str] = []
    in_str2 = False
    esc2 = False
    for ch in head:
        if esc2:
            esc2 = False
            continue
        if in_str2:
            if ch == "\\":
                esc2 = True
            elif ch == '"':
                in_str2 = False
            continue
        if ch == '"':
            in_str2 = True
        elif ch in "{[":
            trim_stack.append("}" if ch == "{" else "]")
        elif ch in "}]":
            if trim_stack:
                trim_stack.pop()
    closed = head + "".join(reversed(trim_stack))
    try:
        out = json.loads(closed)
        if isinstance(out, dict):
            return out
    except json.JSONDecodeError:
        return None
    return None


# --- phase: clarify / plan -------------------------------------------------


def _lang_directive(question: str) -> str:
    """In-payload language steering. The system prompt's «respond in
    Russian» rule alone is unreliable on this abliterated NVFP4
    backbone — the model code-switches to English mid-Russian. A
    runtime user-message directive in the target language anchors
    output much more strongly."""
    if re.search(r"[А-Яа-яЁё]", question):
        return (
            "ВАЖНО: пользователь пишет на русском. ТВОЙ JSON ответ "
            "обязан быть полностью на русском языке — каждое поле, "
            "каждое слово. Английских вкраплений быть не должно. "
            "Если возникает соблазн вставить «professor», «academic», "
            "«work» — переведи: «профессор», «академический», "
            "«работа».\n\n"
        )
    return ""


async def start_session(
    *,
    session: M.ResearchSessionState,
    user_id: str,
    api_key: str | None,
) -> AskUser | PlanReady:
    """First turn — decompose the user's original question."""
    history: list[dict[str, Any]] = [
        {
            "role": "user",
            "content": (
                _lang_directive(session.question)
                + "Research question:\n" + session.question
            ),
        }
    ]
    return await _next_clarify_or_plan(
        session=session,
        history=history,
        user_id=user_id,
        api_key=api_key,
    )


async def add_clarification(
    *,
    session: M.ResearchSessionState,
    user_reply: str,
    user_id: str,
    api_key: str | None,
    force_plan: bool = False,
) -> AskUser | PlanReady:
    """User answered the most recent clarifying question.

    When *force_plan* is True the orchestrator switches to a
    "emit a plan now" prompt and refuses to return another
    :class:`AskUser` reply — used when the user types «хватит /
    stop / достаточно» mid-clarification.
    """
    if session.clarify and session.clarify[-1].answer is None:
        session.clarify[-1].answer = user_reply
    else:
        # Defensive — out-of-band reply; treat as extra context.
        session.clarify.append(M.ClarifyTurn(question="(unsolicited)", answer=user_reply))

    history: list[dict[str, Any]] = [
        {
            "role": "user",
            "content": (
                _lang_directive(session.question)
                + "Research question:\n" + session.question
            ),
        }
    ]
    for turn in session.clarify:
        history.append(
            {"role": "assistant", "content": json.dumps({"phase": "ask", "question": turn.question}, ensure_ascii=False)}
        )
        if turn.answer is not None:
            history.append({"role": "user", "content": turn.answer})

    return await _next_clarify_or_plan(
        session=session,
        history=history,
        user_id=user_id,
        api_key=api_key,
        force_plan=force_plan,
    )


async def _next_clarify_or_plan(
    *,
    session: M.ResearchSessionState,
    history: list[dict[str, Any]],
    user_id: str,
    api_key: str | None,
    force_plan: bool = False,
) -> AskUser | PlanReady:
    """Shared body — call the LLM with the right system prompt and
    interpret its JSON response.

    ``force_plan`` paths through ``_PLAN_NOW_SYSTEM`` instead of the
    default clarify prompt and short-circuits any ``ask`` reply
    into a synthesised single-step plan rather than firing another
    clarify round.
    """
    iteration_n = session.clarify_iterations + 1   # 1-indexed for display
    forced_by_cap = session.clarify_iterations >= M.MAX_CLARIFY_ROUNDS
    forced = force_plan or forced_by_cap

    if forced:
        sys_prompt = _PLAN_NOW_SYSTEM
    else:
        sys_prompt = _CLARIFY_SYSTEM.format(
            iteration_n=session.clarify_iterations,
            iteration_cap=M.MAX_CLARIFY_ROUNDS,
        )

    payload = await _json_chat(
        system=sys_prompt,
        history=history,
        user_id=user_id,
        api_key=api_key,
    )

    phase = payload.get("phase")
    if phase == "error":
        # _json_chat exhausted parse + retry. Surface to user — never
        # quietly substitute a useless single-step «General research»
        # plan that the user can't tell apart from a real one.
        raise ResearchPlanningError(
            "LLM не вернул валидный JSON ни с первой попытки, ни "
            "после повторного запроса. Попробуй /research ещё раз — "
            "если повторится, упростите формулировку вопроса."
        )
    if phase == "ask" and not forced:
        question = (payload.get("question") or "").strip()
        if not question:
            # Model fluffed — fall through to plan.
            pass
        else:
            session.clarify.append(M.ClarifyTurn(question=question))
            return AskUser(question=question, iteration=iteration_n)

    # Plan path (either model said "plan" or we force it).
    raw_steps = payload.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        # No usable steps. Previously we emitted a single-step
        # «General research» fallback, which produced a plan the user
        # could approve but the executor would treat as a useless
        # one-shot. Fail loud instead.
        raise ResearchPlanningError(
            "LLM вернул JSON без шагов плана. Попробуй /research "
            "ещё раз — формулировка вопроса, возможно, слишком "
            "размытая."
        )
    plan_steps = []
    for step in raw_steps[: M.MAX_PLAN_STEPS]:
        if not isinstance(step, dict):
            continue
        plan_steps.append(
            M.PlanStep(
                title=str(step.get("title", "")).strip()[:200] or "Step",
                description=str(step.get("description", "")).strip()[:1000],
            )
        )
    if not plan_steps:
        raise ResearchPlanningError(
            "LLM вернул шаги плана, но ни один не содержал "
            "осмысленного заголовка. Попробуй /research ещё раз."
        )
    summary = str(payload.get("summary") or "").strip()[:500]
    anchor = str(payload.get("search_anchor") or "").strip()[:200]
    raw_entities = payload.get("entities") or []
    entities: list[str] = []
    if isinstance(raw_entities, list):
        for e in raw_entities[:12]:
            cleaned = str(e or "").strip()[:120]
            if cleaned:
                entities.append(cleaned)
    raw_pages = payload.get("target_pages")
    target_pages: int | None = None
    if isinstance(raw_pages, int) and 1 <= raw_pages <= 100:
        target_pages = raw_pages
    elif isinstance(raw_pages, str):
        try:
            n = int(raw_pages.strip())
            if 1 <= n <= 100:
                target_pages = n
        except (TypeError, ValueError):
            pass
    raw_sources = payload.get("target_sources")
    target_sources: int | None = None
    if isinstance(raw_sources, int) and 5 <= raw_sources <= 150:
        target_sources = raw_sources
    elif isinstance(raw_sources, str):
        try:
            n = int(raw_sources.strip())
            if 5 <= n <= 150:
                target_sources = n
        except (TypeError, ValueError):
            pass
    raw_title = payload.get("report_title")
    report_title = ""
    if isinstance(raw_title, str):
        report_title = raw_title.strip()[:200]
    raw_meta = payload.get("formatting_meta")
    formatting_meta: dict | None = None
    if isinstance(raw_meta, dict):
        # Whitelist allowed keys + truncate string values defensively
        # so a runaway model can't blow Redis budget.
        _ALLOWED = (
            "work_type", "institution", "department", "author",
            "supervisor", "city", "year", "topic_full", "udk",
        )
        cleaned: dict[str, str] = {}
        for k in _ALLOWED:
            v = raw_meta.get(k)
            if isinstance(v, str) and v.strip():
                cleaned[k] = v.strip()[:300]
        if cleaned:
            formatting_meta = cleaned
    session.plan = plan_steps
    session.search_anchor = anchor
    session.entities = entities
    session.target_pages = target_pages
    session.target_sources = target_sources
    session.formatting_meta = formatting_meta
    session.report_title = report_title
    session.state = M.AWAITING_PLAN_APPROVAL
    return PlanReady(
        plan=plan_steps,
        summary=summary,
        iterations_used=session.clarify_iterations,
    )


# --- phase: edit-plan ------------------------------------------------------


def replace_plan(*, session: M.ResearchSessionState, free_form: str) -> list[M.PlanStep]:
    """Convert a free-form user-typed plan into ``list[PlanStep]``.

    Each non-empty line becomes one step. Lines starting with a
    digit-and-dot (``1.``) or a dash get the marker stripped.
    """
    steps: list[M.PlanStep] = []
    for line in (free_form or "").splitlines():
        cleaned = line.strip()
        if not cleaned:
            continue
        cleaned = re.sub(r"^[-*•]\s+|^\d+[.)]\s+", "", cleaned)
        if not cleaned:
            continue
        title = cleaned[:200]
        steps.append(M.PlanStep(title=title, description=""))
        if len(steps) >= M.MAX_PLAN_STEPS:
            break
    if not steps:
        # User gave us nothing useful — keep the existing plan as-is.
        return session.plan
    session.plan = steps
    session.state = M.AWAITING_PLAN_APPROVAL
    return steps


# --- phase: execute --------------------------------------------------------


async def execute_plan(
    *,
    session: M.ResearchSessionState,
    user_id: str,
    api_key: str | None,
    redis: Any,
    cancel_event: asyncio.Event,
    session_factory: Any = None,
    plan: str = "free",
    initial_materials: list[dict[str, Any]] | None = None,
    pre_searched_sources: dict[int, list[dict[str, Any]]] | None = None,
) -> AsyncIterator[ProgressEvent | ExecutionDone | MaterialsCheckpoint]:
    """Iterate the plan steps, yielding progress events.

    Resumable: if any step in ``session.plan`` already has
    ``status == "done"`` (e.g. we crashed before completing the
    whole plan), it is skipped on this run and ``initial_materials``
    is used as the seed for the new accumulation. The handler is
    expected to persist materials on every :class:`MaterialsCheckpoint`
    event so a fresh restart can pick up here.

    Cancellation: handler sets *cancel_event* — honoured between
    steps. Mid-LLM cancellation isn't possible without aborting the
    HTTP request.

    Temp scratch: when ``session_factory`` is supplied, fetched
    raw sources are persisted to vault (and cloud, when eligible
    and the source is > 64 KB) under the
    ``temp:research:<sid>`` tag. The handler triggers cleanup at
    session end via :func:`research.temp.cleanup_session`.
    """
    materials: list[dict[str, Any]] = list(initial_materials or [])
    session.state = M.EXECUTING

    pending = sum(1 for s in session.plan if s.status != "done")
    done_already = len(session.plan) - pending
    if done_already:
        yield ProgressEvent(
            message=(
                f"🔄 Возобновлено: {done_already} шагов уже сделано, "
                f"осталось {pending}."
            ),
        )
    else:
        yield ProgressEvent(
            message=f"🚀 Старт: {len(session.plan)} шагов в плане.",
        )

    for idx, step in enumerate(session.plan, start=1):
        # Skip already-completed steps on resume.
        if step.status == "done":
            yield ProgressEvent(
                message=(
                    f"↩ Шаг {idx}/{len(session.plan)}: уже выполнен, "
                    "пропускаю."
                ),
                step_index=idx - 1,
                step_status="done",
            )
            continue

        if cancel_event.is_set():
            yield ProgressEvent(message="⛔ Остановлено пользователем.")
            session.cancelled = True
            session.state = M.CANCELLED
            yield ExecutionDone(materials=materials, error="cancelled")
            return

        step.status = "running"
        yield ProgressEvent(
            message=f"📐 Шаг {idx}/{len(session.plan)}: {step.title}",
            step_index=idx - 1,
            step_status="running",
        )

        findings: dict[str, Any] | None = None
        try:
            pre = (
                (pre_searched_sources or {}).get(idx)
                if pre_searched_sources is not None
                else None
            )
            async for ev in _execute_step_with_tools(
                session=session,
                step=step,
                step_idx=idx,
                user_id=user_id,
                api_key=api_key,
                redis=redis,
                pre_searched=pre,
            ):
                if isinstance(ev, _StepResult):
                    findings = ev.findings
                else:
                    yield ev
            if findings is None:
                raise RuntimeError("step generator finished without _StepResult")
        except Exception as exc:   # noqa: BLE001 - log and keep going
            log.warning(
                "research.execute.step_failed",
                tid=session.tid,
                step=idx,
                error=str(exc),
            )
            step.status = "failed"
            step.output_summary = f"(failed: {exc})"
            yield ProgressEvent(
                message=f"⚠️ Шаг {idx} упал: {exc}",
                step_index=idx - 1,
                step_status="failed",
            )
            yield MaterialsCheckpoint(
                materials=materials, step_index=idx - 1
            )
            continue

        step.status = "done"
        # 4000-char cap (was 1000 — too short for the deep-research
        # synthesis turn to have anything to chew on).
        step.output_summary = findings.get("summary", "")[:4000]
        step.sources_found = findings.get("sources_found", 0)
        step.sources_fetched = findings.get("sources_fetched", 0)
        materials.append(findings)

        # Temp-scratch save: drop fetched sources to vault (+ cloud
        # if eligible) so the user has them available after the
        # report ships and can browse them via /note search.
        # Cleanup runs at session end.
        if session_factory is not None and findings.get("fetched"):
            try:
                from kycai.research.temp import save_step_sources

                manifest = await save_step_sources(
                    session_factory=session_factory,
                    tid=session.tid,
                    plan=plan,
                    session_id=session.session_id,
                    step_idx=idx,
                    step_title=step.title,
                    sources=findings["fetched"],
                )
                step.notes_saved = len(manifest.get("vault", []))
                if step.notes_saved or manifest.get("cloud"):
                    yield ProgressEvent(
                        message=(
                            f"📦 Шаг {idx}: записал "
                            f"{step.notes_saved} в vault, "
                            f"{len(manifest.get('cloud', []))} в cloud."
                        ),
                        step_index=idx - 1,
                        step_status="done",
                    )
            except Exception as exc:  # noqa: BLE001
                log.warning(
                    "research.execute.temp_save_failed",
                    tid=session.tid, step=idx, error=str(exc),
                )

        yield ProgressEvent(
            message=(
                f"✅ Шаг {idx}/{len(session.plan)} готов — "
                f"источников: {step.sources_fetched}/{step.sources_found}"
            ),
            step_index=idx - 1,
            step_status="done",
        )
        yield MaterialsCheckpoint(
            materials=materials, step_index=idx - 1
        )

    session.state = M.AWAITING_FORMAT
    yield ExecutionDone(materials=materials)


def _filter_search_hits(
    hits: list[Any],
    *,
    entities: list[str],
    max_results: int,
) -> list[Any]:
    """Run the Phase B filter pipeline (blacklist → entity gate →
    rerank) over a provider's raw output. Settings flags can disable
    each stage independently for debugging or quick rollback."""
    s = get_settings()
    out = list(hits)
    if s.research_blacklist_enabled:
        out = _F.apply_blacklist(out)
    if s.research_entity_gate_enabled and entities:
        gated = _F.apply_entity_gate(out, entities=entities)
        # STRICT MODE — when entity gate filters everything out, we
        # used to fall back to the blacklist-only set "so the user
        # gets at least something". User report 2026-04-28: that
        # fallback was leaking off-topic SEO («добыча угля» on a
        # VPN-policy query). Better to return ZERO sources for the
        # step — the user sees an honest «0 sources» rather than
        # garbage that looks plausible. The skipped step still gets
        # a synthesised summary («недостаточно данных»); other
        # steps with a healthy entity hit-rate carry the report.
        out = gated
        if not gated:
            log.info(
                "research.filter.entity_gate.zero_pass",
                entities=entities[:8],
            )
    if s.research_relevance_rerank_enabled:
        out = _F.rerank(out, entities=entities, max_results=max_results)
    else:
        out = out[:max_results]
    return out


def _step_query(step: M.PlanStep, anchor: str | None = None) -> str:
    """Build the ``web_search`` query for one plan step. Always
    prepends the research-question anchor so generic step titles
    («Влияние на городскую среду», «Заключение») don't drift to
    unrelated SEO spam — the search engine needs the topic word.
    Phase F.7 lesson learnt the hard way."""
    parts: list[str] = []
    if anchor:
        parts.append(anchor.strip())
    parts.append(step.title)
    if step.description:
        parts.append(step.description)
    return " ".join(p for p in parts if p)


def _per_step_cap(target_sources: int | None, plan_len: int) -> int:
    """Convert the user-asked total ``target_sources`` to a per-step
    fetch cap. Floors at 2 (a one-source step is barely useful),
    ceils at :data:`M.MAX_SOURCES_PER_STEP` (8) so a single step can
    never monopolise the entire research run. None → falls through
    to the legacy default of MAX_SOURCES_PER_STEP."""
    if target_sources is None or plan_len <= 0:
        return M.MAX_SOURCES_PER_STEP
    per_step = (target_sources + plan_len - 1) // plan_len  # ceil
    return max(2, min(per_step, M.MAX_SOURCES_PER_STEP))


async def collect_sources_for_plan(
    *,
    plan: list[M.PlanStep],
    anchor: str | None = None,
    entities: list[str] | None = None,
    target_sources: int | None = None,
) -> list[SourceCandidate]:
    """Run ``web_search`` for every plan step and return the union of
    candidate URLs. Cheap (search-only), no page downloads. The
    handler shows this list to the user for approval before paying
    the full fetch+synthesis cost.

    *anchor* is the research-question topic — it gets prepended to
    each step's query so abstract step titles like «Заключение»
    don't drift to unrelated topics. *entities* drives the Phase B
    filter pipeline (blacklist → entity gate → rerank) — when
    supplied, providers are queried for ~3× the per-step cap and the
    filters trim back to the per-step cap.

    *target_sources* is the user-requested TOTAL count for the whole
    report; we divide by ``len(plan)`` (rounded up, floored at 2,
    capped at ``M.MAX_SOURCES_PER_STEP``) for the per-step cap."""
    out: list[SourceCandidate] = []
    per_step_cap = _per_step_cap(target_sources, len(plan))
    raw_pool_size = per_step_cap * 3
    ents = list(entities or [])
    for idx, step in enumerate(plan, start=1):
        query = _step_query(step, anchor=anchor)
        try:
            # Phase A research-deep-overhaul — fan out across direct
            # academic APIs (Wikipedia, OpenAlex, Crossref) AND the
            # SearXNG chain. Single-provider mode (``web_search``) was
            # leaving us with bottom-of-barrel SEO when SearXNG's
            # primary engines (DDG / Brave / Bing) were rate-limited.
            hits = await web_search_research(
                query,
                max_results=raw_pool_size,
                anchor=anchor,
            )
        except Exception as exc:  # noqa: BLE001
            log.info("research.precollect.failed", error=str(exc), step=idx)
            continue
        # Phase B — blacklist → entity gate → rerank. Defaults trim
        # the bulk to per_step_cap via rerank's max_results; if all
        # stages are flag-disabled we still cap to the same number
        # for a stable bubble size.
        hits = _filter_search_hits(
            hits, entities=ents, max_results=per_step_cap
        )
        for entry in hits:
            url = getattr(entry, "url", None) or (
                entry.get("url") if isinstance(entry, dict) else None
            )
            if not url:
                continue
            title = getattr(entry, "title", None) or (
                entry.get("title", "") if isinstance(entry, dict) else ""
            )
            snippet = getattr(entry, "snippet", None) or (
                entry.get("snippet", "") if isinstance(entry, dict) else ""
            )
            out.append(SourceCandidate(
                step_idx=idx,
                step_title=step.title,
                url=url,
                title=str(title or ""),
                snippet=str(snippet or "")[:240],
            ))
    return out


async def _execute_step_with_tools(
    *,
    session: M.ResearchSessionState,
    step: M.PlanStep,
    step_idx: int,
    user_id: str,
    api_key: str | None,
    redis: Any,
    pre_searched: list[dict[str, Any]] | None = None,
) -> AsyncIterator[ProgressEvent | _StepResult]:
    """Run one plan step. Strategy:

      1. ``web_search`` for the step's keywords (skipped when
         ``pre_searched`` is supplied — handler-side approval flow
         already collected and curated the URL list).
      2. ``web_fetch`` each surviving URL → markdown. ProgressEvent
         is yielded BEFORE every fetch so the user sees which source
         is being read live.
      3. LLM summarises into a structured finding (final yield is a
         :class:`_StepResult` carrying the dict).
    """
    # Per-step cap derived from the user-asked total target_sources.
    # When a pre-approved list comes in from the handler-side flow
    # the user already curated it — respect their selection in full
    # rather than truncating.
    per_step_cap = _per_step_cap(
        session.target_sources, len(session.plan),
    )

    # Search (or use the pre-approved list).
    if pre_searched is not None:
        search_results: list[Any] = list(pre_searched)
    else:
        query = _step_query(
            step, anchor=session.search_anchor or session.question,
        )
        search_results = []
        try:
            # Phase A research-deep-overhaul — same fan-out as
            # collect_sources_for_plan. Used only when this step is
            # being run without a pre-approved source list.
            search_results = await web_search_research(
                query,
                max_results=per_step_cap * 3,
                anchor=session.search_anchor or session.question,
            )
        except Exception as exc:  # noqa: BLE001
            log.info("research.search.failed", error=str(exc), step=step_idx)
            search_results = []
        # Phase B — same filter chain as the precollect path so the
        # filter regimen matches whether the user approved sources or
        # the step ran direct.
        search_results = _filter_search_hits(
            search_results,
            entities=session.entities,
            max_results=per_step_cap,
        )

    sources_found = len(search_results)

    # If the user pre-approved sources, honour their full list;
    # otherwise enforce per_step_cap.
    fetch_cap = (
        len(search_results) if pre_searched is not None else per_step_cap
    )
    fetched: list[dict[str, str]] = []
    for entry in search_results[:fetch_cap]:
        url = getattr(entry, "url", None) or (
            entry.get("url") if isinstance(entry, dict) else None
        )
        if not url:
            continue
        title = getattr(entry, "title", None) or (
            entry.get("title", "") if isinstance(entry, dict) else ""
        )
        # Live progress: surface the URL we're about to read so the
        # user knows we're actually working, not stuck.
        short_title = str(title or url)[:80]
        yield ProgressEvent(
            message=f"📖 Читаю: {short_title}",
            step_index=step_idx - 1,
            step_status="reading",
        )
        try:
            # Hard 25s cap per source — web_fetch's internal cascade
            # can stack three providers' timeouts otherwise. A single
            # unresponsive host shouldn't be able to wedge the whole
            # research run.
            content = await asyncio.wait_for(
                web_fetch(url, max_chars=8000),
                timeout=25.0,
            )
        except (Exception, asyncio.TimeoutError) as exc:  # noqa: BLE001
            log.info(
                "research.fetch.failed",
                url=url[:80], error=str(exc), step=step_idx,
            )
            continue
        if not content:
            continue
        fetched.append(
            {
                "url": url,
                "title": str(title or ""),
                "content": content[:8000],
            }
        )
        if len(fetched) >= fetch_cap:
            break

    # Build the system prompt for synthesis-of-this-step.
    sys_prompt = _EXECUTE_STEP_SYSTEM.format(
        idx=step_idx,
        total=len(session.plan),
        title=step.title,
        description=step.description or "(no extra description)",
    )
    history: list[dict[str, Any]] = [
        {"role": "user", "content": "Research question:\n" + session.question},
    ]
    if fetched:
        materials = "\n\n".join(
            f"### Source {i + 1}: {f['title']}\nURL: {f['url']}\n{f['content']}"
            for i, f in enumerate(fetched)
        )
        history.append(
            {
                "role": "user",
                "content": "Sources for this step:\n\n" + materials,
            }
        )
    else:
        history.append(
            {
                "role": "user",
                "content": (
                    "No web sources were available for this step. "
                    "Produce the best summary you can from your own "
                    "training knowledge, citing zero URLs."
                ),
            }
        )

    # Phase C research-deep-overhaul — cards path. When enabled, run
    # the schema-validated extractor over every fetched source IN
    # PARALLEL (semaphore-bounded) and persist the resulting list on
    # the step finding. Synthesis-v2 will use these instead of the
    # legacy free-form ``summary``. The legacy summary is still
    # produced so the v1 path remains a no-code-change rollback.
    cards_collected: list[dict[str, Any]] = []
    if get_settings().research_cards_enabled and fetched:
        from kycai.research.cards import ClaimCard as _CC
        from kycai.research.extract import (
            extract_claims_from_source as _extract,
        )
        sem = asyncio.Semaphore(3)

        async def _one(f: dict[str, str]) -> list[_CC]:
            async with sem:
                return await _extract(
                    source_url=f["url"],
                    source_title=f["title"],
                    source_content=f["content"],
                    entities=session.entities,
                    research_question=session.question,
                    user_id=user_id,
                    api_key=api_key,
                )

        yield ProgressEvent(
            message=f"📑 Шаг {step_idx}: извлекаю утверждения…",
            step_index=step_idx - 1,
            step_status="extracting",
        )
        per_source = await asyncio.gather(
            *[_one(f) for f in fetched], return_exceptions=True
        )
        for batch in per_source:
            if isinstance(batch, BaseException):
                log.info(
                    "research.cards.extract_error",
                    error=str(batch)[:200], step=step_idx,
                )
                continue
            for c in batch or []:
                cards_collected.append(c.model_dump())
        log.info(
            "research.cards.collected",
            step=step_idx, n=len(cards_collected),
            sources=len(fetched),
        )

    yield ProgressEvent(
        message=f"🧠 Шаг {step_idx}: синтезирую…",
        step_index=step_idx - 1,
        step_status="synthesising",
    )
    payload = await _json_chat(
        system=sys_prompt,
        history=history,
        user_id=user_id,
        api_key=api_key,
    )

    yield _StepResult(findings={
        "step_idx": step_idx,
        "title": step.title,
        "summary": payload.get("summary", ""),
        "sources": [
            s for s in payload.get("sources", [])
            if isinstance(s, str)
        ],
        "confidence": payload.get("confidence", "low"),
        "sources_found": sources_found,
        "sources_fetched": len(fetched),
        # Raw fetched material — persisted to vault/cloud temp by the
        # caller; stripped from the synthesis payload below to keep
        # token cost reasonable.
        "fetched": fetched,
        # Phase C — present only when ``research_cards_enabled`` was
        # True at step time. Empty list = no usable cards extracted.
        "cards": cards_collected,
    })


# --- phase: deliver --------------------------------------------------------


async def synthesise_report(
    *,
    session: M.ResearchSessionState,
    materials: list[dict[str, Any]],
    user_id: str,
    api_key: str | None,
) -> str:
    """Produce the Markdown source for the final report. The file
    builder transforms it into the user's chosen format (docx / md /
    txt).

    Phase C — when ``research_cards_enabled`` and at least one card
    was extracted across the steps, the source-locked
    ``synthesise_report_v2`` runs first. If it returns empty
    (degenerate cards, LLM error), we fall back to the legacy free-
    form path so the user always gets *some* report.
    """
    s_settings = get_settings()
    if s_settings.research_cards_enabled:
        from kycai.research.synthesise_v2 import (
            collect_cards_from_materials as _collect_cards,
            synthesise_report_v2 as _synth_v2,
        )
        if _collect_cards(materials):
            v2_md, dropped = await _synth_v2(
                session=session,
                materials=materials,
                user_id=user_id,
                api_key=api_key,
            )
            if v2_md:
                # Phase D — adversarial audit. Imported lazily so the
                # Phase C deploy doesn't have to ship Phase D wiring.
                if s_settings.research_skeptic_enabled:
                    try:
                        from kycai.research.audit import (
                            apply_audit as _apply_audit,
                            audit_report as _audit_report,
                        )
                        cards = _collect_cards(materials)
                        findings = await _audit_report(
                            report_md=v2_md,
                            cards=cards,
                            user_id=user_id,
                            api_key=api_key,
                        )
                        if findings:
                            v2_md = _apply_audit(v2_md, findings)
                    except Exception as exc:  # noqa: BLE001
                        log.warning(
                            "research.audit.skipped",
                            user_id=user_id, error=str(exc)[:200],
                        )
                return v2_md
            log.warning(
                "research.synthesise_v2.empty_falling_back",
                user_id=user_id, dropped_citations=len(dropped),
            )
    # Phase F.7 — feed the synth turn the actual source text, not
    # just the per-step LLM summary. A 5-15k-word deep-research
    # report needs concrete evidence to quote/paraphrase from. We
    # cap each excerpt at 6000 chars so 5 sources × 8 steps stays
    # within ~240 KB ≈ 60k input tokens, leaving room for a 65k
    # output payload inside the model's 128k context.
    sections: list[str] = [
        "Research question:\n" + session.question,
        "Plan (for structure reference only — re-organise by theme "
        "in the report):\n"
        + "\n".join(
            f"  - {s.title}: {s.description}" for s in session.plan
        ),
        "Per-step findings and sources:",
    ]
    for m in materials:
        sections.append(
            f"\n### Step {m.get('step_idx', '?')}: {m.get('title', '')}"
        )
        if summary := m.get("summary"):
            sections.append(f"\nLLM summary of this step:\n{summary}")
        fetched = m.get("fetched") or []
        if fetched:
            sections.append("\nRaw source excerpts (use these as "
                            "primary evidence):")
            for i, f in enumerate(fetched, 1):
                excerpt = (f.get("content") or "")[:6000]
                if not excerpt.strip():
                    continue
                sections.append(
                    f"\n--- Source {i}: {f.get('title','')} "
                    f"({f.get('url','')}) ---\n{excerpt}"
                )
    user_text = "\n\n".join(sections)

    parts: list[str] = []
    async for chunk in handle_streaming(
        user_text,
        "research_synthesis",
        history=[{"role": "system", "content": _SYNTHESIS_SYSTEM}],
        api_key=api_key,
        user_id=user_id,
    ):
        parts.append(chunk)
    return "".join(parts).strip()


__all__ = [
    "AskUser",
    "ExecutionDone",
    "PlanReady",
    "ProgressEvent",
    "add_clarification",
    "execute_plan",
    "replace_plan",
    "start_session",
    "synthesise_report",
]
