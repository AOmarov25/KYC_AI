"""Tool-augmented conversation loop with 4-layer auto-detection (Phase 5.3).

Public entry point: :func:`handle_tooled_conversation`. Called by
:mod:`kycai.telegram.ai_commands` for ``/ask`` / ``/search`` / ``/code``
in the next bundle (C.1). Composes:

  L1 — pre-routing heuristic (:mod:`kycai.agents.router_heuristic`)
  L2 — signal-dispatched system prompt (:mod:`kycai.agents.system_prompts`)
       + tool surface (:mod:`kycai.agents.tool_definitions`)
  L3 — LLM via LiteLLM proxy with ``tool_choice`` gate
  L4 — post-processing: Sources auto-inject, strong_yes-but-no-search alarm
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
from datetime import UTC, date, datetime
from collections.abc import Awaitable, Callable
from typing import Any, Literal
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import structlog

from kycai.agents.router_heuristic import assess_search_need
from kycai.agents.prompts_v2 import build_chat_prompt_v2, prompt_revision_active
from kycai.agents.subagent import run_subagent
from kycai.agents import subagents as _subagents_registry  # noqa: F401 — registers planner
from kycai.agents.system_prompts import build_system_prompt, is_list_intent
from kycai.agents.tool_definitions import get_all_tools
from kycai.agents.tool_executor import TOOL_EXECUTORS
from kycai.config.settings import get_settings
from kycai.vault.agent_context import VaultAgentContext
from kycai.tools.weather import is_weather_intent
from kycai.llm.lite_client import (
    BudgetExceededError,
    _extra_body_with_user,
    _is_budget_error,
    _resolve_client,
)
from kycai.llm.sampling import SAMPLING
from kycai.observability.metrics import (
    inc_heuristic_signal,
    inc_search_missed,
    inc_search_without_fetch,
    observe_agent_iterations,
)

log = structlog.get_logger(__name__)

# Max URLs stitched into an auto-injected Sources block. Upper bound per
# run is max_results (5) * max_iterations (5) = 25; 5 keeps the block
# readable (operator guidance, matches Claude Code citation cap).
_SOURCES_CAP = 5

_TIMEOUT_MESSAGE = (
    "Не удалось завершить поиск за несколько итераций. "
    "Попробуйте переформулировать запрос.\n\n"
    "Unable to finish after several iterations. Please rephrase the query."
)

_GENERIC_LLM_FAILURE = (
    "⚠️ Временная ошибка LLM. Попробуйте ещё раз через минуту.\n"
    "Temporary LLM error. Please retry in a minute."
)

# Phase 6B.0 Mode B — deterministic refuse when daily quota is exhausted
# BEFORE any fetch/weather call succeeded. Without this short-circuit the
# model falls back to stale snippets + its own prior knowledge and
# fabricates numbers (observed in smoke as "$108k-$112k" for BTC when
# CoinGecko ground truth was $75.9k). Firing only when fetched_ok=False
# avoids false-positives on partial-quota runs that still got real data.
_QUOTA_EXHAUSTED_MESSAGE = (
    "⚠️ Дневной лимит поиска и выборки контента исчерпан, а проверенных "
    "данных для точного ответа ещё не набралось. Попробуйте завтра или "
    "сформулируйте запрос иначе.\n\n"
    "⚠️ Daily search/fetch quota exhausted before enough verified data "
    "was gathered. Please retry later or rephrase your query."
)

# Matches "Sources:", "Sources :", "sources:" at the start of a line —
# any heading-style reference list so the L4 auto-injector doesn't
# stomp an answer that already cites.
_SOURCES_HEADING_RE = re.compile(r"(?im)^\s*sources?\s*:\s*$")

# 2026-04-26 — bare-create honesty regex. Catches the abliterated
# chat model's habit of replying «✅ создал / ✅ Готово / saved» on
# a bare «Создай заметку» turn even when ``vault_create_note`` was
# never invoked. The post-loop pass below uses this to deterministic-
# ally rewrite the model's lie into a friendly question for title +
# body + folder. Patterns intentionally narrow — only past-tense /
# completion-state claims, only when paired with the «note» noun
# within 60 chars or in the same short reply.
_BARE_CREATE_LIE_RE = re.compile(
    r"(?i)\b("
    r"созда[лнао]|сделал|сохрани[лао]|записал|готов[ао]?|"
    r"created|saved|stored|done"
    r")\b"
)

# 2026-04-26 — vault honesty post-check. Maps a regex over the model's
# final reply to the vault tool that MUST have run successfully for
# the claim to be true. If the regex fires but the corresponding tool
# is absent from ``vault_success_tools``, the post-loop honesty pass
# overwrites the reply with a deterministic, honest fallback so the
# user is never told a CRUD op happened when it didn't. Patterns are
# Russian + English; case-insensitive. The patterns deliberately match
# only assertive past-tense / completion-state phrasing — not future-
# tense («создам / I will create») which the model uses while the tool
# call is still pending.
_VAULT_CLAIM_PATTERNS: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (
        re.compile(
            r"(?i)\b(?:создан[аоы]?|сохранен[аоы]?|записан[аоы]?|"
            r"добавлен[аоы]?|готов[ао]?|created|saved|stored|added)\b"
            r".{0,40}\b(?:заметк\w+|note)\b"
            r"|\b(?:заметк\w+|note)\b.{0,40}\b"
            r"(?:создан[аоы]?|сохранен[аоы]?|записан[аоы]?|"
            r"добавлен[аоы]?|created|saved|stored|added)\b"
        ),
        "vault_create_note",
        "create",
    ),
    (
        re.compile(
            r"(?i)\b(?:удален[аоы]?|стерт[аоы]?|снесен[аоы]?|"
            r"deleted|removed)\b"
            r".{0,40}\b(?:заметк\w+|note)\b"
            r"|\b(?:заметк\w+|note)\b.{0,40}\b"
            r"(?:удален[аоы]?|стерт[аоы]?|снесен[аоы]?|"
            r"deleted|removed)\b"
        ),
        "vault_delete_note",
        "delete",
    ),
    (
        re.compile(
            r"(?i)\b(?:переименован[аоы]?|renamed)\b"
            r".{0,40}\b(?:заметк\w+|note)\b"
            r"|\b(?:заметк\w+|note)\b.{0,40}\b"
            r"(?:переименован[аоы]?|renamed)\b"
        ),
        "vault_rename_note",
        "rename",
    ),
    (
        re.compile(
            r"(?i)\b(?:перемещен[аоы]?|перенесен[аоы]?|moved)\b"
            r".{0,40}\b(?:заметк\w+|note)\b"
            r"|\b(?:заметк\w+|note)\b.{0,40}\b"
            r"(?:перемещен[аоы]?|перенесен[аоы]?|moved)\b"
        ),
        "vault_move_note",
        "move",
    ),
    (
        re.compile(
            r"(?i)\b(?:обновлен[аоы]?|изменен[аоы]?|"
            r"updated|edited|changed)\b"
            r".{0,40}\b(?:заметк\w+|note)\b"
            r"|\b(?:заметк\w+|note)\b.{0,40}\b"
            r"(?:обновлен[аоы]?|изменен[аоы]?|"
            r"updated|edited|changed)\b"
        ),
        # Either a full update or an append counts.
        "vault_update_or_append",
        "update",
    ),
)


def _detect_vault_hallucination(
    text: str, vault_success_tools: set[str]
) -> str | None:
    """Return the *kind* of CRUD op the model claimed without actually
    running the tool — ``"create" | "delete" | "rename" | "move" |
    "update"`` — or ``None`` if all claims are backed by a successful
    tool call. Used by the agent loop's post-loop honesty pass.
    """
    if not text:
        return None
    for pattern, required, kind in _VAULT_CLAIM_PATTERNS:
        if not pattern.search(text):
            continue
        if required == "vault_update_or_append":
            if (
                "vault_update_note" in vault_success_tools
                or "vault_append_note" in vault_success_tools
            ):
                continue
            return kind
        if required not in vault_success_tools:
            return kind
    return None

# Phase 5.5 Bug B — search-engine result URLs must never appear in the
# Sources block. When the LLM dropped the fetched content and cited its
# own query URL (wap.yandex.com/search?text=...), users saw broken
# citations. Strip these out at the tool_urls accumulation step.
_SEARCH_URL_RE = re.compile(
    r"(?:^|\.)(?:yandex|google|bing|duckduckgo|baidu|yahoo)\.[a-z.]+/search"
    r"|(?:^|\.)(?:yandex|google|bing|duckduckgo)\.[a-z.]+/\?.*q="
    r"|wap\.yandex\.[a-z.]+"
    r"|/search\?(?:q|query|text)="
    r"|duckduckgo\.com/html",
    re.IGNORECASE,
)

# Tracking/referrer params — strip so two URLs that differ only in UTM
# counters dedup correctly.
_TRACKING_PARAMS = frozenset(
    {
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "fbclid",
        "gclid",
        "yclid",
        "mc_eid",
        "mc_cid",
        "ref",
        "referrer",
    }
)


def _is_search_url(url: str) -> bool:
    try:
        p = urlparse(url)
    except Exception:
        return False
    target = f"{p.netloc}{p.path}{'?' + p.query if p.query else ''}"
    return bool(_SEARCH_URL_RE.search(target))


def _strip_tracking(url: str) -> str:
    try:
        p = urlparse(url)
    except Exception:
        return url
    if not p.query:
        return url
    kept = [
        (k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if k not in _TRACKING_PARAMS
    ]
    return urlunparse(p._replace(query=urlencode(kept)))


Role = Literal["reasoning", "coder", "auto", "chat"]

_ROLE_TO_MODEL: dict[Role, str] = {
    "reasoning": "kus-reasoning",
    "coder": "kus-coder",
    # ``chat`` pins the cheap Alex2 GGUF tier — used by /ask which is
    # explicitly a quick conversational answer, not a reasoning task.
    "chat": "kus-chat",
    # ``auto`` lets the LiteLLM complexity router pick kus-chat /
    # kus-reasoning / kus-coder based on prompt features. Used for
    # unprefixed plain-text messages so trivial chitchat lands on the
    # cheap kus-chat tier; explicit /think /code commands pin their
    # tier directly.
    "auto": "kycai",
}


def _query_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def _extract_tid(user_id: str) -> int | None:
    """Parse the integer telegram id out of the ``tg:<int>`` user_id."""
    if not user_id.startswith("tg:"):
        return None
    try:
        return int(user_id[3:])
    except ValueError:
        return None


# Phase E.20 — orchestration-shape detector. The local abliterated
# reasoning model does not voluntarily pick ``spawn_subagent`` under
# ``tool_choice="auto"`` (verified empirically by the parallel subagent
# dormancy investigation). Rather than rely on a soft prompt nudge,
# the agent loop runs the planner subagent synchronously when the user
# message looks like a multi-step DESIGN / ANALYZE / RESEARCH task and
# injects the plan as a system directive. Triggers cover Russian +
# English imperatives most commonly used to ask for an architecture /
# trade-off / comparison answer.
_ORCHESTRATION_TRIGGERS = re.compile(
    r"\b("
    # Russian DESIGN
    r"спроектир\w*|разработ\w+\s+(архитектур|систем|схем|план)|"
    r"спланируй|проанализируй|сравни|"
    # Russian RESEARCH / multi-step
    r"исследуй|пошагов\w*|подробн\w+\s+обоснован|"
    # English DESIGN
    r"design|architect|design\s+a|build\s+a\s+(?:system|architecture)|"
    # English ANALYZE / RESEARCH
    r"analy[sz]e|compare|trade.?offs?|step.?by.?step|"
    r"deep\s+dive|comprehensive\s+(?:analysis|comparison)"
    r")\b",
    re.IGNORECASE,
)
_ORCHESTRATION_MIN_WORDS = int(
    # Phase G — lowered 30→10 after empirical re-test. Real production
    # DESIGN/ANALYZE queries are SHORTER than the audit's 13-17 estimate:
    # «Спроектируй distributed event-sourcing для KYC pipeline с CQRS
    # и Saga, дай trade-offs» = 12 words; «Сравни Postgres logical
    # replication, Debezium CDC и Kafka Streams для нашего event
    # pipeline.» = 13 words. The 30-word floor was excluding nearly
    # every orchestration ask; 15 still missed real queries; 10 is the
    # empirical floor where the imperative-verb regex starts carrying
    # the discrimination weight rather than the word count.
    # Configurable via env so future audits can tune without code change.
    __import__("os").environ.get("ORCHESTRATION_MIN_WORDS", "10")
)


def _looks_like_orchestration(text: str) -> bool:
    """Heuristic: True iff *text* reads like a planning / orchestration ask.

    Returns False on short queries (<30 words) or queries with no
    DESIGN/ANALYZE keyword. Conservative on purpose — false positives
    cost a planner call (~3-5s extra latency); false negatives just
    skip the pre-pass and the loop runs as before.
    """
    if not text:
        return False
    if len(text.split()) < _ORCHESTRATION_MIN_WORDS:
        return False
    return bool(_ORCHESTRATION_TRIGGERS.search(text))


# ── 2026-04-26 storage-intent gate ───────────────────────────────────────
#
# Three rounds of prompt-level disambiguation (system prompt TERMINOLOGY +
# tool descriptions) failed to stop the abliterated chat model from either
# (a) calling vault_list_notes for «хранилище» and (b) inventing an empty-
# cloud story without any tool call at all. This is a deterministic gate
# that runs BEFORE the first LLM iteration: when the user message matches
# an unambiguous "show me my cloud / show me my notes" pattern, the agent
# forces ``tool_choice`` to the corresponding specific function, so the
# model physically cannot skip the call or pick the wrong surface.
#
# Conservative — only matches phrases with an imperative show-verb +
# cloud/storage/notes keyword + nothing else. Anything subordinate
# («расскажи про моё хранилище», «удали файл из облака») falls back to
# the standard tool_choice="auto" path.

_CLOUD_LIST_INTENT_RE = re.compile(
    r"^\s*(?:"
    # variant A — explicit imperative: «покажи моё хранилище»
    r"(?:покажи|показать|выведи|выводи|что\s+(?:у\s+меня\s+)?в|что\s+в|"
    r"list|show(?:\s+me)?|просмотр(?:и)?)\s+"
    # Phase F.1 — accept «моём» / «моей» / «моими» (locative + instrumental)
    # in addition to nominative «моё / мою / мои» — the prior regex only
    # caught nominative, so «что в моём облаке» fell through.
    r"(?:мо\w+\s+|my\s+)?"
    r"(?:хранилищ\w*|облак\w*|cloud|storage|файл\w*|files?)"
    r"|"
    # variant B — bare noun phrase: «моё хранилище», «хранилище», «my files»
    r"(?:мо\w+\s+|my\s+)?"
    r"(?:хранилищ\w*|облак\w*|cloud|storage|файл\w*|files?)"
    r")[\s.,!?]*$",
    re.IGNORECASE,
)


# Phase F.1 — cloud_delete intent detector. Same family as
# _CLOUD_LIST_INTENT_RE but for «удали X из облака» / «снеси X» /
# «delete X from cloud» phrasings. Empirically the abliterated
# reasoning model under tool_choice="auto" frequently emits a plain-text
# «Удалил X из облака» without a real tool_call when conversation
# history already contains a similar prior claim — see the 2026-04-27
# bad.bat report and the Phase E.20 / E.22 dormancy investigations
# for the same model-side behaviour. This detector lets the agent loop
# force tool_choice="cloud_delete" on iteration 1 to bypass the
# prompt-level rule the model is ignoring.
_CLOUD_DELETE_INTENT_RE = re.compile(
    r"^\s*(?:"
    # 1) Russian: «удали / снеси / сотри / выкинь X из облака» —
    # explicit cloud anchor REQUIRED so we don't hijack vault deletes
    # like «удали заметку».
    r"(?:удал[иь]|удалить|снеси|сотри|выкин(?:ь|и|уть))\s+"
    r".+?\s+из\s+(?:облак\w*|хранилищ\w*|cloud|storage)"
    r"|"
    # 2) Russian word-order variant: «удали из облака X»
    r"(?:удал[иь]|удалить|снеси|сотри|выкин(?:ь|и|уть))\s+"
    r"из\s+(?:облак\w*|хранилищ\w*)\s+\S+"
    r"|"
    # 3) English: «delete / remove / drop / wipe X from cloud»
    r"(?:delete|remove|drop|wipe)\s+"
    r".+?\s+from\s+(?:my\s+)?(?:cloud|storage|files?)"
    r"|"
    # 4) Bulk operations targeting the cloud surface specifically.
    # «очисти / сотри всё / wipe (out) / clear (my) cloud / storage»
    r"(?:очисти|сотри\s+всё|wipe(?:\s+out)?|clear)\s+"
    r"(?:всё\s+)?"
    r"(?:из\s+|from\s+)?"
    r"(?:мо\w+\s+|my\s+)?"
    r"(?:облак\w*|хранилищ\w*|cloud|storage)"
    r"|"
    # 5) Russian: «удали папку/файл/директорию X» — file/folder nouns
    # unambiguously point at cloud surface (vault holds «заметки», not
    # folders or files); the vault delete intent already excludes
    # these keywords so this alt cleanly covers the gap left by «from
    # cloud» being implicit when the user just listed their cloud.
    r"(?:удал[иь]|удалить|снеси|сотри|выкин(?:ь|и|уть))\s+"
    r"(?:папк\w+|файл\w*|директор\w+|архив\w*)\s+.+"
    r"|"
    # 6) English variant for the same.
    r"(?:delete|remove|drop|wipe)\s+"
    r"(?:the\s+)?(?:folder|file|directory|archive)\s+.+"
    r")[\s.,!?]*$",
    re.IGNORECASE,
)

# Phase F.2 — micro/sandbox intent detectors. Same family as cloud_delete:
# the abliterated reasoning model fabricates entire execution narratives
# («скопирован из облака», «Результаты работы:», «график построен») when
# tool_choice='auto' lets it skip the tool round-trip. We force a
# specific tool on iter 1 to physically prevent the silent text reply.
#
# Two flavours:
#   • TRANSFER  — «закинь / залей / скопируй X в микро» → force cloud_read
#                 to start the cross-surface chain. Model picks micro_write
#                 next iteration with the real content.
#   • RUN       — «запусти / прогони / выполни X» → force micro_run.
_MICRO_TRANSFER_INTENT_RE = re.compile(
    r"^\s*(?:"
    # Russian: «закинь / положи / залей / скопируй / перенеси / загрузи /
    # отправь / запихни [что-то] в микро/sandbox/песочницу/workspace».
    r"(?:закинь|закидывай|положи|залей|скопируй|перенеси|загрузи|"
    r"отправь|запихни|пробрось|переложи)"
    r"\s+(?:.+?\s+)?"
    r"в\s+(?:микро\w*|sandbox|песочниц\w*|workspace|/workspace)"
    r"|"
    # English: «put / copy / move / upload / drop / send X to/into
    # micro/sandbox/workspace».
    r"(?:put|copy|move|upload|drop|send|push)"
    r"\s+(?:.+?\s+)?"
    r"(?:into|to|in)\s+(?:micro\w*|sandbox|workspace|/workspace)"
    r")[\s\S]*$",
    re.IGNORECASE,
)

_MICRO_RUN_INTENT_RE = re.compile(
    r"^\s*(?:"
    # Russian: «запусти / прогони / выполни / стартани X».
    r"(?:запусти(?:те)?|запустить|прогони|прогнать|выполни(?:те)?|"
    r"выполнить|стартани|сделай\s+запуск|run|execute|start)"
    r"\s+\S.*"
    r"|"
    # Bare imperatives without object — only the strongest verbs.
    r"(?:запусти|прогони|выполни|run\s+it|execute\s+it)"
    r")[\s.,!?]*$",
    re.IGNORECASE,
)


def _micro_intent_tool(text: str) -> str | None:
    """Phase F.2 — return the tool name to force on iter 1, or None.

    Transfer-style intents («закинь файл в микро») return ``cloud_read``
    because the chain MUST start by reading file content from cloud
    before micro_write can land it. Run-style intents («запусти X»)
    return ``micro_run`` directly.
    """
    if not text:
        return None
    if _MICRO_TRANSFER_INTENT_RE.match(text):
        return "cloud_read"
    if _MICRO_RUN_INTENT_RE.match(text):
        return "micro_run"
    return None


_VAULT_LIST_INTENT_RE = re.compile(
    r"^\s*(?:"
    # variant A — explicit imperative: «покажи мои заметки»
    r"(?:покажи|показать|выведи|выводи|что\s+(?:у\s+меня\s+)?в|что\s+в|"
    r"list|show|перечисл(?:и|ить))\s+"
    r"(?:мои\s+|мо[еёяюий]+\s+|my\s+)?"
    r"(?:заметк\w*|notes?)"
    r"|"
    # variant B — bare noun phrase: «мои заметки», «заметки», «my notes»
    r"(?:мои\s+|мо[еёяюий]+\s+|my\s+)?"
    r"(?:заметк\w*|notes?)"
    r")[\s.,!?]*$",
    re.IGNORECASE,
)

# Bare «create note» — no subject (no «про X» / «about Y» / explicit
# content). When this matches we strip vault_create_note from tools so
# the model cannot fabricate a placeholder note; it has to ask the user
# for title + body in plain text.
_VAULT_CREATE_BARE_INTENT_RE = re.compile(
    r"^\s*(?:создай|создать|сохрани|записать|запиши|"
    r"добавь|добавить|create|add|new|make|save)\s+"
    r"(?:мне\s+|для\s+меня\s+|me\s+|a\s+|the\s+)?"
    r"(?:новую\s+|new\s+|свежую\s+|еще\s+одну\s+|another\s+)?"
    r"(?:заметк\w*|notes?)"
    r"\s*(?:новую|свежую|пожалуйста|please)?"
    r"[\s.,!?]*$",
    re.IGNORECASE,
)


# 2026-04-26 — surface-context detector. The agent loop currently
# exposes ~30 tools (vault + cloud + micro + web + meta) on every
# turn. Empirically the abliterated reasoning model's tool-selection
# probability degrades from ~80% (8 tools, pre-OpenRouter era) to
# ~30-40% with that many — attention dilutes across schemas, the
# 4-step pipeline (intent → pick tool → assemble args → emit XML)
# product probability collapses, and the model bails to plain chat.
# Filtering tools by message surface (only vault tools on a vault
# question, only cloud on a cloud question, etc.) restores the
# pre-OpenRouter operating point on each individual surface without
# disrupting genuinely cross-surface flows (where no single context
# dominates and we keep the full registry).
_VAULT_CONTEXT_RE = re.compile(
    r"\b(?:заметк\w+|notes?|vault|обсидиан|obsidian|"
    r"slug|/[a-z0-9][a-z0-9-]+)\b",
    re.IGNORECASE,
)
_CLOUD_CONTEXT_RE = re.compile(
    r"\b(?:хранилищ\w*|облак\w*|cloud|storage|"
    r"файл\w+|files?|nextcloud|disk|диск)\b",
    re.IGNORECASE,
)
_SANDBOX_CONTEXT_RE = re.compile(
    # Verbs: run / execute / launch in RU + EN.
    r"\b(?:исполн(?:и|ить|яй|ите)?|выполн(?:и|ить|яй|ите)?|"
    r"запусти(?:те)?|прогони|"
    r"run\s+code|run\s+(?:this|the|my)|execute|launch|"
    # Cross-surface transfer verbs. «перекинь / переложи / скинь /
    # вытащи / забери / pull» almost always mean cross-surface
    # work (cloud↔micro). Phase F.4 2026-04-27: classifying these as
    # sandbox-context is correct because the *sandbox* surface keeps
    # both ``cloud_*`` and ``micro_*`` available — matches the actual
    # data flow needed. Cloud-only surface would strip micro_* and
    # the model would fabricate the read, as it did on
    # «перекинь пнг и тхт в облако».
    r"перекинь|переложи|скинь|вытащи|забери|закинь|"
    r"положи|копируй|скопируй|перенеси|"
    r"pull|copy\s+from|move\s+from|"
    # Generic mentions — both Latin and Cyrillic spellings.
    r"sandbox|micro|microsandbox|"
    r"микро\w*|песочниц\w*|"
    # «workspace» / «воркспейс» / «/workspace» — naming the sandbox
    # mount surface counts as a sandbox-context signal.
    r"workspace|воркспейс\w*|воркспэйс\w*|"
    r"питон\s+скрипт|python\s+(?:script|code)|"
    r"bash\s+скрипт|shell\s+(?:script|command))\b"
    # /workspace path literal.
    r"|/workspace\b"
    # Filename patterns — ANY token ending in a script extension
    # is a strong signal we're in execute / sandbox context. Covers
    # «запусти plot.py», «debug script.sh», «run analysis.py» etc.
    r"|(?<!\w)\S+\.(?:py|sh|js|ts|rb|pl|lua|R)\b",
    re.IGNORECASE,
)


def _surface_intent(text: str) -> str | None:
    """Return the dominant tool-surface for *text*: ``"vault"`` |
    ``"cloud"`` | ``"sandbox"`` | ``None``.

    Resolution rules (priority order):
      1. **sandbox wins** when present — execute-flow («запусти X.py
         с файлом Y.csv») routinely mentions a cloud file, which
         would otherwise trip cloud-surface and strip ``micro_*``.
         The sandbox variant of ``_filter_tools_by_surface``
         intentionally KEEPS ``cloud_*`` so the model can still
         fetch the file from cloud, write to /workspace, and run.
      2. **vault** if ONLY vault keywords are present.
      3. **cloud** if ONLY cloud keywords are present (no sandbox,
         no vault).
      4. ``None`` for keyword-free or vault+cloud-mixed messages —
         keep the full registry.
    """
    if not text:
        return None
    has_vault = bool(_VAULT_CONTEXT_RE.search(text))
    has_cloud = bool(_CLOUD_CONTEXT_RE.search(text))
    has_sandbox = bool(_SANDBOX_CONTEXT_RE.search(text))
    if has_sandbox:
        return "sandbox"
    if has_vault and not has_cloud:
        return "vault"
    if has_cloud and not has_vault:
        return "cloud"
    return None


# Tool families used by :func:`_filter_tools_by_surface` to drop
# off-surface schemas from the registry on a per-turn basis.
_VAULT_TOOL_NAMES: frozenset[str] = frozenset({
    "vault_list_notes", "vault_get_note", "vault_create_note",
    "vault_update_note", "vault_append_note", "vault_delete_note",
    "vault_search", "vault_move_note", "vault_list_backlinks",
    "vault_find_broken_links", "vault_get_revision_history",
    "vault_rollback_revision",
})
_CLOUD_TOOL_NAMES: frozenset[str] = frozenset({
    "cloud_list", "cloud_read", "cloud_write",
    "cloud_save_attachment", "cloud_delete", "cloud_search",
    "cloud_archive", "cloud_extract",
})
_SANDBOX_TOOL_NAMES: frozenset[str] = frozenset({
    "micro_run", "micro_write", "micro_read", "micro_ls",
    "micro_status",
})

# Phase F.5 — tools whose successful invocation can produce a
# fabrication-prone synthesis claim («удалил X», «сохранил Y», «запустил
# Z»). Read-only tools (cloud_list, cloud_read, micro_ls, vault_search,
# web_search, …) may also be misdescribed by the model, but the failure
# mode is much narrower (wrong content summary) and not worth the
# extra LLM-call latency per turn. Used by the agent_loop guided-
# synthesis gate.
_MUTATING_TOOL_NAMES: frozenset[str] = frozenset({
    # cloud — write / delete / pack / unpack
    "cloud_delete", "cloud_write", "cloud_save_attachment",
    "cloud_archive", "cloud_extract",
    # sandbox — run is mutating because of side effects + outputs
    "micro_run", "micro_write",
    # cross-surface byte transfer (Phase F.6)
    "cloud_to_micro", "micro_to_cloud",
    # vault — anything that changes notes / structure
    "vault_create_note", "vault_update_note", "vault_append_note",
    "vault_delete_note", "vault_move_note", "vault_rollback_revision",
    # delivery — sends a file to the user's chat
    "build_file",
})


def _filter_tools_by_surface(
    tools: list[dict[str, Any]] | None, surface: str | None
) -> list[dict[str, Any]] | None:
    """Drop off-surface tool schemas. ``web_*``, ``build_file``,
    ``chat_recall``, ``spawn_subagent`` are surface-neutral and stay
    in every variant.

    Note: sandbox-surface keeps ``cloud_*`` because the typical
    execute flow is «file lives in the user's cloud → download via
    cloud_read → micro_write → micro_run». Cutting cloud_* would
    leave the model with no way to fetch the script. Cloud-surface
    likewise keeps ``micro_*`` not stripped — but since cloud-only
    asks rarely cross over, that's a smaller risk.
    """
    if not tools or surface is None:
        return tools
    if surface == "vault":
        drop = _CLOUD_TOOL_NAMES | _SANDBOX_TOOL_NAMES
    elif surface == "cloud":
        drop = _VAULT_TOOL_NAMES | _SANDBOX_TOOL_NAMES
    elif surface == "sandbox":
        # Keep cloud_* so the model can fetch scripts/data files
        # from cloud → write to /workspace → run.
        drop = _VAULT_TOOL_NAMES
    else:
        return tools
    return [
        t for t in tools
        if t.get("function", {}).get("name") not in drop
    ]


# 2026-04-26 — single-note delete intent. Matches «удали [заметку] X»,
# «delete note X», «снеси X» etc. The captured group is the free-form
# target name (slug, full title, or partial). Bulk-delete («удали все»)
# and cross-surface deletes («удали файл», «удали из памяти», «удали
# папку») are excluded so the model still arbitrates those. We resolve
# the captured target against the user's live notes BEFORE the first
# LLM iteration so the model receives the canonical slug as a HARD
# FACT, then we force ``tool_choice=vault_delete_note`` on iter 1 so
# it physically cannot reply «удалена» without actually invoking the
# tool. The previous «collapsed to one-shot deletion» fix only helps
# when the tool is called at all — abliterated chat models routinely
# emit a fake success message with no tool call, which this gate
# catches.
_VAULT_DELETE_INTENT_RE = re.compile(
    r"^\s*"
    r"(?:удали(?:те)?|удалить|сотри(?:те)?|снеси(?:те)?|снести|"
    r"delete|remove|drop)"
    r"\s+"
    # Block bulk + cross-surface phrasings.
    r"(?!"
    r"(?:все|всё|all)\b|"
    r"(?:файл|папк|папку|папки|folder|file)\w*\b|"
    r"(?:из\s+памяти|memory|чат|chat|сообщ|message|"
    r"диалог|проект|project)\b"
    r")"
    # Optional «заметк[уи] / note» prefix.
    r"(?:заметк[уи]\s+|note\s+|notes?\s+)?"
    # Target name (greedy; trailing punctuation stripped).
    r"(.+?)"
    r"[\s.,!?]*$",
    re.IGNORECASE,
)


# 2026-04-26 — vault CRUD intent regexes. Each one pairs with
# :func:`_vault_crud_intent` to detect a specific operation and
# (when applicable) extract the target slug + payload. Force
# ``tool_choice`` on iter 1 the same way the delete gate does so the
# model physically cannot reply with a fabricated success.
#
# create-with-content: «создай заметку <title-then-body>» — covers
# both single-line («создай заметку Тест») and multi-line («создай
# заметку Тест\nЭто тело») variants. Bare-create
# («создай заметку.») already drops the tool entirely on the existing
# `_VAULT_CREATE_BARE_INTENT_RE` path, so this regex requires
# non-empty content after the noun.
_VAULT_CREATE_INTENT_RE = re.compile(
    r"^\s*"
    r"(?:создай|создать|сохрани|сохранить|записать|запиши|"
    r"добавь|добавить|create|add|new|make|save)"
    r"\s+"
    r"(?:мне\s+|для\s+меня\s+|me\s+|a\s+|the\s+)?"
    r"(?:новую\s+|new\s+|свежую\s+)?"
    r"(?:заметк[уи]|notes?)"
    r"\s+"
    r"(.+)"
    r"$",
    re.IGNORECASE | re.DOTALL,
)

# update / overwrite: «обнови заметку X на Y» / «измени заметку X»
_VAULT_UPDATE_INTENT_RE = re.compile(
    r"^\s*"
    r"(?:обнови(?:те)?|обновить|измени(?:те)?|изменить|перепиши(?:те)?|"
    r"переписать|замени(?:те)?|заменить|update|edit|change|"
    r"replace|overwrite|rewrite)"
    r"\s+"
    r"(?:заметк[уи]|note)"
    r"\s+"
    r"(.+)"
    r"$",
    re.IGNORECASE | re.DOTALL,
)

# append: «добавь к заметке X текст Y» / «допиши в X»
_VAULT_APPEND_INTENT_RE = re.compile(
    r"^\s*"
    r"(?:добавь|добавить|допиши|дописать|append)"
    r"\s+"
    r"(?:в|к|to)\s+"
    r"(?:заметк[уеи]|note)"
    r"\s+"
    r"(.+)"
    r"$",
    re.IGNORECASE | re.DOTALL,
)

# move: «перемести заметку X в папку Y»
_VAULT_MOVE_INTENT_RE = re.compile(
    r"^\s*"
    r"(?:перемести(?:те)?|переместить|перенеси(?:те)?|перенести|"
    r"move|relocate)"
    r"\s+"
    r"(?:заметк[уи]|note)\s+"
    r"(.+?)"
    r"\s+(?:в|в\s+папку|to|into|to\s+folder)\s+"
    r"(?:папк[уи]\s+|folder\s+)?"
    r"(.+?)"
    r"[\s.,!?]*$",
    re.IGNORECASE,
)


def _vault_create_intent_payload(text: str) -> str | None:
    """Return the title+body payload after «создай заметку» or
    ``None`` if the message is not a content-bearing create intent.

    Bare-create phrasings («создай заметку», «создай новую заметку»)
    return ``None`` — those go through the BARE CREATE ASK directive
    in :func:`handle_tooled_conversation`, which tells the model to
    ask the user for title + body + folder before invoking the tool.
    """
    if not text:
        return None
    if _is_bare_vault_create(text):
        return None
    m = _VAULT_CREATE_INTENT_RE.match(text)
    if not m:
        return None
    payload = (m.group(1) or "").strip()
    return payload or None


def _vault_update_intent_target(text: str) -> str | None:
    """Return the free-form target string from an «обнови заметку X»
    message. The string still needs slug-resolution.
    """
    if not text:
        return None
    m = _VAULT_UPDATE_INTENT_RE.match(text)
    if not m:
        return None
    return ((m.group(1) or "").strip()) or None


def _vault_append_intent_target(text: str) -> str | None:
    """Return the free-form target string from a «добавь в заметку X»
    message.
    """
    if not text:
        return None
    m = _VAULT_APPEND_INTENT_RE.match(text)
    if not m:
        return None
    return ((m.group(1) or "").strip()) or None


def _vault_move_intent_target(text: str) -> tuple[str, str] | None:
    """Return ``(target_name, folder_name)`` from a «перемести заметку
    X в папку Y» message, or ``None`` if no match.
    """
    if not text:
        return None
    m = _VAULT_MOVE_INTENT_RE.match(text)
    if not m:
        return None
    name = (m.group(1) or "").strip().strip("«»\"'`").lstrip("/")
    folder = (m.group(2) or "").strip().strip("«»\"'`")
    if not name or not folder:
        return None
    return name, folder


def _storage_intent(text: str) -> str | None:
    """Return ``'cloud'`` / ``'vault'`` / ``None`` for an unambiguous
    «list my <surface>» phrasing. Only fires on top-level imperative
    phrasings — anything subordinate flows through normal routing.
    """
    if not text:
        return None
    if _CLOUD_LIST_INTENT_RE.match(text):
        return "cloud"
    if _VAULT_LIST_INTENT_RE.match(text):
        return "vault"
    return None


def _is_cloud_delete_intent(text: str) -> bool:
    """Phase F.1 — True iff *text* reads like an imperative cloud
    delete: «удали X из облака», «снеси sleep_analysis.py», «delete
    plot.py from cloud», «очисти облако».

    Conservative on purpose. The detector requires either an explicit
    cloud-surface anchor («из облака» / «from cloud») OR a bulk-op
    phrasing («очисти облако»); otherwise generic «удали X» falls
    through to the existing vault_delete_note path so we don't
    accidentally hijack vault deletes onto the cloud surface.
    """
    if not text:
        return False
    return bool(_CLOUD_DELETE_INTENT_RE.match(text))


def _is_bare_vault_create(text: str) -> bool:
    """True iff *text* is a contentless «create a note» request
    (no «про X» subject, no body, no source material). Used to strip
    ``vault_create_note`` from tools for this turn so the model has to
    ask for title + body instead of fabricating placeholder content.
    """
    if not text:
        return False
    return bool(_VAULT_CREATE_BARE_INTENT_RE.match(text))


def _vault_delete_target(text: str) -> str | None:
    """Return the free-form target string from a «удали X» message,
    or ``None`` if the message is not a single-note delete intent.
    The string still needs to be resolved to a canonical slug.

    The captured target is returned verbatim (only outer quotes and a
    leading «/» are trimmed) — Russian inflection on the noun
    «заметк[уи]» is left in place so :func:`_resolve_delete_candidate`
    can apply stem-based fuzzy matching against the user's titles.
    """
    if not text:
        return None
    m = _VAULT_DELETE_INTENT_RE.match(text)
    if not m:
        return None
    target = (m.group(1) or "").strip().strip("«»\"'`")
    target = target.lstrip("/").strip()
    return target or None


_WORD_RE = re.compile(r"[\w-]+", re.UNICODE)


def _stem(word: str, n: int = 3) -> str:
    """Lowercase prefix of *word* up to *n* chars — cheap stem proxy
    that survives Russian noun/adjective inflection («Новая» / «Новую»
    / «Новой» all stem to «нов» at n=3). Three is short enough to
    survive most case/gender endings while still rejecting unrelated
    words at the multi-word AND boundary used by :func:`_stems_match`.
    """
    w = word.lower()
    return w[:n] if len(w) > n else w


def _stems_match(target: str, title: str, *, n: int = 3) -> bool:
    """True iff every word in *target* (length > 1) has a stem-prefix
    match in *title*. Single-letter words («X», «А») are skipped to
    avoid spurious matches. Tolerant of Russian inflection («Удали
    Новую заметку» vs title «Новая заметка») without a real
    morphological analyser.
    """
    t_words = [w for w in _WORD_RE.findall(target) if len(w) > 1]
    n_words = _WORD_RE.findall(title)
    if not t_words or not n_words:
        return False
    title_stems = {_stem(w, n) for w in n_words}
    for tw in t_words:
        if _stem(tw, n) not in title_stems:
            return False
    return True


def _resolve_delete_candidate(
    target: str, notes: list[tuple[str, str]]
) -> tuple[str | None, list[tuple[str, str]]]:
    """Resolve *target* (free-form name) against the user's live notes.

    Returns ``(canonical_slug, ambiguous_candidates)``. On unique hit
    the slug is returned and the candidates list is empty. On 0 or >1
    matches the slug is ``None``; for >1 matches the candidates list
    has the conflicting (slug, title) tuples for a clarification reply.
    The match cascade is:
      1. exact slug
      2. exact title (case-insensitive)
      3. slugified target == slug
      4. substring on title (CI), either direction
      5. all-stem-words present in title (Russian inflection tolerant)
      6. only ONE live note total — fall back to it (the user
         unambiguously meant «that one note»)
    Stops at the first stage that yields any match.
    """
    if not target or not notes:
        return None, []
    target_clean = target.strip().lstrip("/").strip()
    if not target_clean:
        return None, []
    target_lower = target_clean.lower()

    # Stage 1: exact slug match.
    slug_hits = [
        (s, t) for s, t in notes
        if s == target_clean or s == target_lower
    ]
    if len(slug_hits) == 1:
        return slug_hits[0][0], []
    if len(slug_hits) > 1:
        return None, slug_hits

    # Stage 2: exact title match (CI).
    title_hits = [(s, t) for s, t in notes if t.lower() == target_lower]
    if len(title_hits) == 1:
        return title_hits[0][0], []
    if len(title_hits) > 1:
        return None, title_hits

    # Stage 3: slugified target == slug.
    try:
        from kycai.vault.paths import slugify
        target_slug = slugify(target_clean)
    except Exception:  # noqa: BLE001
        target_slug = ""
    if target_slug:
        slug2 = [(s, t) for s, t in notes if s == target_slug]
        if len(slug2) == 1:
            return slug2[0][0], []
        if len(slug2) > 1:
            return None, slug2

    # Stage 4: substring on title (CI) — either direction.
    sub_hits = [
        (s, t) for s, t in notes
        if target_lower in t.lower() or t.lower() in target_lower
    ]
    if len(sub_hits) == 1:
        return sub_hits[0][0], []
    if len(sub_hits) > 1:
        return None, sub_hits

    # Stage 5: all target stems present in title — handles Russian
    # inflection on the title word and on the noun «заметку».
    stem_hits = [(s, t) for s, t in notes if _stems_match(target_clean, t)]
    if len(stem_hits) == 1:
        return stem_hits[0][0], []
    if len(stem_hits) > 1:
        return None, stem_hits

    # Stage 6: single-note shortcut — if the user has exactly one
    # live note, «удали ...» is unambiguous regardless of phrasing.
    if len(notes) == 1:
        return notes[0][0], []

    return None, []




def _subagents_enabled_for(user_id: str) -> bool:
    """Phase C.0 — resolve SUBAGENTS_ENABLED + SUBAGENTS_ADMIN_ONLY for this call.

    Env flags (both default-safe):
      SUBAGENTS_ENABLED    master switch (default false)
      SUBAGENTS_ADMIN_ONLY canary gate (default true)

    Returns True only when the master switch is on AND either the
    canary is disabled (open to everyone) or the caller's telegram id
    is in settings.admin_ids_set.
    """
    if os.environ.get("SUBAGENTS_ENABLED", "false").lower() != "true":
        return False
    admin_only = os.environ.get("SUBAGENTS_ADMIN_ONLY", "true").lower() == "true"
    if not admin_only:
        return True
    tid = _extract_tid(user_id)
    if tid is None:
        return False
    return tid in get_settings().admin_ids_set


class _ToolFunctionProxy:
    """Minimal duck-type for ``msg.tool_calls[i].function``.

    Streaming tool calls arrive as delta fragments (name + arguments
    split across chunks). After accumulation we need an object that
    looks like the non-streaming ``message.tool_calls[i].function``
    that the rest of the loop already expects.
    """

    __slots__ = ("name", "arguments")

    def __init__(self, name: str, arguments: str) -> None:
        self.name = name
        self.arguments = arguments


class _ToolCallProxy:
    __slots__ = ("id", "function")

    def __init__(self, id_: str, name: str, arguments: str) -> None:
        self.id = id_
        self.function = _ToolFunctionProxy(name, arguments)


class _MessageProxy:
    __slots__ = ("content", "tool_calls")

    def __init__(
        self, content: str | None, tool_calls: list[_ToolCallProxy]
    ) -> None:
        self.content = content
        self.tool_calls = tool_calls


# ── fallback tool-call parser ─────────────────────────────────────────────────
# Some Qwen3-family models (notably the Huihui-Qwen3.6 abliterated NVFP4 variant
# we run on vllm-reasoning) emit tool calls in the pythonic-XML format even when
# vLLM is configured with the qwen3_xml parser, which expects JSON-in-XML. The
# XML parser fails silently and returns the raw text as content, so the bot
# streams `<tool_call><function=...>…</tool_call>` straight into the chat
# instead of executing the tool. This fallback runs client-side: if the model
# response contains a `<tool_call>` block and no structured tool_calls, we
# extract function+parameters from the text ourselves.

# The opening ``<tool_call>`` wrap is often stripped by the upstream vLLM
# parser (qwen3_xml consumes it before failing to parse the inner body as
# JSON), leaving the bare ``<function=…>…</function></tool_call>`` fragment in
# content. Tolerate all four combinations of optional wrap tags.
_PY_TOOL_CALL_RE = re.compile(
    r"(?:<tool_call>\s*)?"
    r"<function=([^>\s]+)>(.*?)</function>"
    r"\s*(?:</tool_call>)?",
    re.DOTALL,
)
_PY_PARAM_RE = re.compile(
    r"<parameter=([^>\s]+)>(.*?)</parameter>", re.DOTALL
)


def _coerce_py_param(raw: str) -> Any:
    v = raw.strip()
    if v == "true":
        return True
    if v == "false":
        return False
    if v == "null":
        return None
    try:
        return int(v)
    except ValueError:
        pass
    try:
        return float(v)
    except ValueError:
        pass
    if (v.startswith("[") and v.endswith("]")) or (
        v.startswith("{") and v.endswith("}")
    ):
        try:
            return json.loads(v)
        except json.JSONDecodeError:
            pass
    return v


def _parse_pythonic_tool_calls(
    content: str,
) -> tuple[str, list[_ToolCallProxy]]:
    """Extract ``<tool_call>…<function=NAME>…</function>…</tool_call>`` blocks.

    Returns (cleaned_content_without_blocks, tool_calls). If no blocks
    matched, returns (content, []).
    """
    tool_calls: list[_ToolCallProxy] = []
    cleaned_parts: list[str] = []
    last_end = 0
    for i, m in enumerate(_PY_TOOL_CALL_RE.finditer(content)):
        cleaned_parts.append(content[last_end : m.start()])
        last_end = m.end()
        name = m.group(1).strip()
        args: dict[str, Any] = {}
        for p in _PY_PARAM_RE.finditer(m.group(2)):
            args[p.group(1).strip()] = _coerce_py_param(p.group(2))
        call_id = (
            "fallback_"
            + hashlib.md5(f"{i}:{name}".encode()).hexdigest()[:16]
        )
        tool_calls.append(
            _ToolCallProxy(
                call_id, name, json.dumps(args, ensure_ascii=False)
            )
        )
    cleaned_parts.append(content[last_end:])
    return "".join(cleaned_parts).strip(), tool_calls


def _safe_json_parse(raw: str) -> dict[str, Any] | None:
    """Parse tool arguments; return ``None`` on malformed input.

    vLLM extracts tool-call arguments from raw generation text; the tool
    schema's ``strict`` flag is accepted but not enforced
    (vllm#15526, #16313). Malformed JSON DOES happen in practice.
    """
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(parsed, dict):
        return None
    return parsed


def _render_sources_block(url_pairs: list[tuple[str, str]]) -> str:
    """Render a deduped, capped Sources: block matching the system-prompt spec."""
    seen: set[str] = set()
    deduped: list[tuple[str, str]] = []
    for title, url in url_pairs:
        if url and url not in seen:
            seen.add(url)
            deduped.append((title, url))
        if len(deduped) >= _SOURCES_CAP:
            break
    lines = ["Sources:"]
    for title, url in deduped:
        safe_title = (title or url).strip()
        lines.append(f"- {safe_title} — {url}")
    return "\n".join(lines)


ProgressPhase = Literal[
    "analyzing",
    "searching",
    "fetching",
    "weather",
    "synthesizing",
    "done",
]


async def handle_tooled_conversation(
    user_id: str,
    user_message: str,
    *,
    role: Role = "reasoning",
    history: list[dict[str, Any]] | None = None,
    force_tool_use: bool = False,
    max_iterations: int = 15,
    redis: Any,
    api_key: str | None = None,
    current_date: date | None = None,
    extra_system: str = "",
    progress_cb: Any = None,
    delta_cb: Callable[[str], Awaitable[None]] | None = None,
    vault_context: VaultAgentContext | None = None,
    session_factory: Any = None,
    settings: Any = None,
    plan: str | None = None,
) -> str:
    """Run one user turn through the 4-layer tool-calling agent loop.

    *progress_cb* — optional ``async (phase: ProgressPhase) -> None``
    callback fired at lifecycle boundaries so the Telegram handler can
    drive OpenClaw-style `progress` preview status markers. Callback
    errors are swallowed and logged — they must never break the loop.

    *delta_cb* — optional ``async (text_chunk: str) -> None`` callback
    fired with each content delta from the LLM stream. When provided
    the function switches to streaming mode (``stream=True``); tool
    calls are accumulated from delta fragments and executed as usual.
    When omitted the function stays in the classic non-streaming path
    for backward compatibility.
    """
    today = current_date or datetime.now(UTC).date()

    async def _emit(phase: str) -> None:
        if progress_cb is None:
            return
        try:
            await progress_cb(phase)
        except Exception as cb_exc:  # noqa: BLE001
            log.debug("agent_loop.progress_cb_failed", phase=phase, error=str(cb_exc))

    await _emit("analyzing")

    # ── L1: heuristic pre-routing ────────────────────────────────────────
    assess = assess_search_need(user_message)
    inc_heuristic_signal(assess.signal)
    log.debug(
        "agent_loop.assess",
        signal=assess.signal,
        reason=assess.reason,
        query_hash=_query_hash(user_message),
    )

    # ── L2: system prompt + tool schemas ────────────────────────────────
    weather = is_weather_intent(user_message)
    list_ = is_list_intent(user_message)
    # Phase A — dispatch by PROMPT_REVISION. v1 keeps legacy behaviour;
    # v2 swaps in Track 4 §4.2 drafts (persona + untrusted-notes top +
    # tone + vault rubric + refusal floor). Both builders share the same
    # signature so downstream kwargs don't change.
    _prompt_builder = (
        build_chat_prompt_v2 if prompt_revision_active() == "v2" else build_system_prompt
    )
    system_prompt = _prompt_builder(
        assess.signal,
        reason=assess.reason,
        current_date=today,
        weather_intent=weather,
        list_intent=list_,
    )
    # Qwen chat template enforces "system message ONLY at position 0" — merge
    # any caller-supplied extra system content (e.g. profile + RAG context)
    # into the single leading system message instead of appending a second.
    #
    # Phase 20 — isolated chats short-circuit ALL injection sources
    # except this leading system prompt + the chat's own message
    # history. Read the flag once up front so the rest of the
    # injection block (extra_system / /memory / context prompts /
    # temp directive) can branch on it without re-querying.
    _is_isolated = False
    _is_temporary = False
    if session_factory is not None and user_id.startswith("tg:"):
        try:
            _tid_for_flags = int(user_id[3:])
            from kycai.chats.repository import get_active_chat_flags

            async with session_factory() as _flag_session:
                _is_temporary, _is_isolated = await get_active_chat_flags(
                    _flag_session, _tid_for_flags,
                )
        except Exception as _exc:  # noqa: BLE001
            log.debug("agent_loop.flags_load_failed", error=str(_exc))

    if _is_isolated:
        system_prompt = (
            f"{system_prompt}\n\n"
            "──── ISOLATED CHAT ────\n"
            "This chat is ISOLATED. The user has explicitly chosen "
            "to work without their personal context. You see ONLY:\n"
            "  * Your own (bot) system prompt above.\n"
            "  * This conversation's own message history.\n"
            "You do NOT see and MUST NOT mention or pretend to "
            "use:\n"
            "  * The user's /memory preferences.\n"
            "  * Their profile / goals / display name.\n"
            "  * Their vault notes.\n"
            "  * Their cloud files.\n"
            "  * Other chats (no chat_recall is available).\n"
            "  * The microsandbox.\n"
            "  * Per-chat / per-project context prompts.\n"
            "If the user asks 'do you remember X' / 'у меня в "
            "vault было Y' / 'что я говорил в другом чате', tell "
            "them this chat is isolated and you have no access to "
            "those sources. Suggest they switch to a non-isolated "
            "chat if they want their saved data back in scope."
        )
    elif extra_system.strip():
        system_prompt = f"{system_prompt}\n\n{extra_system.strip()}"

    # Phase 15 — user-editable memory (``/memory``). Sits BELOW the
    # bot's rules and any caller-injected context, but ABOVE the
    # per-chat / per-project context prompts so the user's global
    # preferences still win when they don't conflict with the chat
    # scope. Treated by the LLM as preferences, not policy.
    # Skipped entirely for isolated chats (Phase 20).
    if (
        not _is_isolated
        and session_factory is not None
        and user_id.startswith("tg:")
    ):
        try:
            tid_for_mem = int(user_id[3:])
            from kycai.profile.memory import format_for_prompt, get_memory

            async with session_factory() as _mem_session:
                _user_mem = await get_memory(_mem_session, tid_for_mem)
            _mem_block = format_for_prompt(_user_mem)
            if _mem_block:
                system_prompt = f"{system_prompt}\n\n{_mem_block}"
        except Exception as _exc:  # noqa: BLE001
            log.debug("agent_loop.user_memory_load_failed", error=str(_exc))

    # Phase 18 — context prompts (per-project + per-chat). LOWEST
    # priority among user-set hints — sit below ``/memory`` so a
    # global preference can override a stale chat-context if they
    # disagree. Broader scope (project) renders first; per-chat
    # follows so the LLM reads "general rules" → "this project" →
    # "this thread" in increasing specificity.
    # Phase 20 — skipped for isolated chats.
    if (
        not _is_isolated
        and session_factory is not None
        and user_id.startswith("tg:")
    ):
        try:
            tid_for_ctx = int(user_id[3:])
            from kycai.chats.context import (
                format_for_prompt as _format_ctx,
                resolve_for_user,
            )

            async with session_factory() as _ctx_session:
                _project_ctx, _chat_ctx = await resolve_for_user(
                    _ctx_session, tid_for_ctx
                )
            _ctx_block = _format_ctx(
                project_context=_project_ctx,
                chat_context=_chat_ctx,
            )
            if _ctx_block:
                system_prompt = f"{system_prompt}\n\n{_ctx_block}"
        except Exception as _exc:  # noqa: BLE001
            log.debug(
                "agent_loop.context_prompt_load_failed", error=str(_exc),
            )

    # Phase 19 — temporary chat directive. When the user's active
    # chat is flagged ``is_temporary``, the row + its messages will
    # be hard-deleted on the next chat / project switch. In that
    # window the bot must NOT auto-write to /memory, vault, or
    # cloud — only when the user explicitly asks. Telegraph that
    # to the LLM so it doesn't proactively suggest "let me save
    # this for you" responses.
    # ``_is_temporary`` was loaded earlier alongside ``_is_isolated``.
    # Isolated chats already strip everything; the temp directive
    # only matters for non-isolated temp chats.
    if _is_temporary and not _is_isolated:
        _temp_block = (
            "──── TEMPORARY CHAT ────\n"
            "This chat is flagged TEMPORARY — the user "
            "intends it to be ephemeral. The row will be "
            "hard-deleted on the next chat or project "
            "switch.\n"
            "While here:\n"
            "  * DO NOT proactively save anything to "
            "``/memory``, vault, or cloud. Don't suggest "
            "saving either.\n"
            "  * If the user EXPLICITLY asks ('save this', "
            "'put it in my vault', 'сохрани в облако'), do "
            "exactly that — explicit asks override the "
            "no-save default.\n"
            "  * Treat the conversation as scratch. Don't "
            "build long-term context."
        )
        system_prompt = f"{system_prompt}\n\n{_temp_block}\n"
    # Phase C.0 — spawn_subagent tool is gated behind SUBAGENTS_ENABLED +
    # admin-only canary. Resolved once per turn; re-verified before each
    # actual dispatch below (defense in depth).
    enable_subagents = _subagents_enabled_for(user_id)
    tools = get_all_tools(today, enable_subagents=enable_subagents)
    # Phase 8C — expose vault_* tools when the caller supplies a vault
    # context (Telegram text handler). ACL is re-checked inside the
    # executor, so even if the model tries to call a gated tool the
    # response is a structured error, not a data leak.
    if vault_context is not None and not _is_isolated:
        tools = [*tools, *vault_context.get_tools()]

    # Phase 20 — isolation gate. Strip every tool that touches the
    # user's persistent state. Keep only the neutral research /
    # weather tools so the LLM can still answer factual questions
    # without leaking — or appearing to read from — the user's
    # account data. This is enforced AT THE PROMPT LEVEL (the
    # model never sees the tool schemas), independent of the
    # per-tool executor checks elsewhere.
    if _is_isolated:
        _ISOLATED_TOOL_ALLOWLIST = {
            "web_search", "web_fetch", "weather_fetch",
        }
        tools = [
            t for t in tools
            if (t.get("function", {}).get("name") in _ISOLATED_TOOL_ALLOWLIST)
        ]

    # 2026-04-26 storage-intent tool pruning — when the user asks an
    # unambiguous «list my <surface>» query, drop the OTHER surface's
    # listing tool from the registry for this turn. Three rounds of
    # prompt-level rules failed to stop the abliterated chat model from
    # calling vault_list_notes on iteration 2 ("for completeness")
    # after a forced cloud_list on iteration 1. With the cross-surface
    # tool physically absent from ``tools=``, the synthesis pass can
    # only describe the surface the user actually asked about.
    _storage_intent_kind = _storage_intent(user_message)
    if _storage_intent_kind == "cloud":
        tools = [
            t for t in tools
            if t.get("function", {}).get("name") not in {
                "vault_list_notes", "vault_search", "vault_get_note",
            }
        ]
    elif _storage_intent_kind == "vault":
        tools = [
            t for t in tools
            if t.get("function", {}).get("name") not in {
                "cloud_list", "cloud_read", "cloud_search",
            }
        ]

    # 2026-04-26 — surface-aware tool pruning. When the user message
    # is unambiguously about one tool family (vault / cloud /
    # sandbox), drop the off-surface schemas entirely. This roughly
    # halves the tool count seen by the model on every typical turn,
    # restoring the pre-OpenRouter operating point where tool-call
    # adherence was reliable. Surface-neutral tools (web_*,
    # build_file, chat_recall, spawn_subagent) stay in every variant.
    _surface = _surface_intent(user_message)
    if _surface is not None:
        before = len(tools or [])
        tools = _filter_tools_by_surface(tools, _surface) or []
        if before != len(tools):
            log.info(
                "agent_loop.surface_filter_applied",
                user_id=user_id,
                surface=_surface,
                tools_before=before,
                tools_after=len(tools),
            )

    # 2026-04-26 — bare «создай заметку» without any content.
    # Strip vault_create_note from tools so the model cannot fabricate
    # placeholder title + body and must ask the user for them. The
    # description already says «ask», but the model sometimes ignores
    # it in favour of being «helpful» with default values like
    # «Новая заметка / Это новая заметка...». Tool absence is the
    # only enforcement that survives.
    # 2026-04-26 — bare-create directive. The user asked «создай
    # заметку» / «create note» with NO title, NO body, and NO folder.
    # Instead of fabricating a placeholder note, inject a directive
    # asking the model to ASK for those three pieces in the user's
    # language and wait for the follow-up message. The tool stays
    # in the registry and ``tool_choice`` stays ``auto`` for this
    # turn — the model is supposed to NOT call any vault tool, just
    # answer with the question. If the model ignores the directive
    # and calls vault_create_note anyway with garbage args, that
    # call will fail validation and the model will fall back to
    # asking the user; that is the correct self-healing behaviour.
    _bare_vault_create = _is_bare_vault_create(user_message)
    if _bare_vault_create:
        system_prompt = (
            system_prompt
            + "\n──── BARE CREATE NOTE ASK ────\n"
            + "User asked to create a note but did NOT specify a "
            + "title, body, or folder. DO NOT call vault_create_note "
            + "yet — instead reply in the user's language with a "
            + "short, friendly question that asks for THREE things "
            + "in one go:\n"
            + "  1) название (title)\n"
            + "  2) содержимое (body, can be left empty)\n"
            + "  3) папка (folder; optional — default is inbox)\n"
            + "Format the ask as ONE message; do not stream a "
            + "multi-step interrogation. Do NOT claim that a note "
            + "has been created — nothing has been created yet. The "
            + "next user message will provide these details, and "
            + "THEN you call vault_create_note with the supplied "
            + "title + body + folder.\n"
            + "──── END ────\n"
        )

    # 2026-04-26 — vault delete-intent gate. The chat model has been
    # observed emitting «✅ Заметка удалена» without ever calling
    # vault_delete_note. We pre-resolve the user-named target against
    # the user's live notes and inject the canonical slug as a HARD
    # FACT, then force ``tool_choice=vault_delete_note`` on iter 1 so
    # the model physically cannot skip the call. The honesty
    # injection at the post-call site only catches the case the tool
    # WAS called — this gate covers the case the model never invoked
    # the tool to begin with.
    _delete_force = False
    _delete_target_slug: str | None = None
    _delete_target_text = _vault_delete_target(user_message)
    if (
        _delete_target_text is not None
        and vault_context is not None
    ):
        try:
            _live = await vault_context.list_active_notes(limit=200)
        except Exception as exc:  # noqa: BLE001 — fall back to model
            log.warning(
                "agent_loop.delete_gate_list_failed",
                user_id=user_id,
                error=str(exc),
            )
            _live = []
        if _live:
            _resolved, _ambig = _resolve_delete_candidate(
                _delete_target_text, _live
            )
            _registered_names = {
                t.get("function", {}).get("name")
                for t in (tools or [])
                if t.get("type") == "function"
            }
            if (
                _resolved is not None
                and "vault_delete_note" in _registered_names
            ):
                _delete_force = True
                _delete_target_slug = _resolved
                _matched_title = next(
                    (t for s, t in _live if s == _resolved), _resolved
                )
                system_prompt = (
                    system_prompt
                    + "\n──── DELETE TARGET RESOLVED ────\n"
                    + f"User asked to delete «{_delete_target_text}».\n"
                    + f"This unambiguously matches one live note:\n"
                    + f"  slug:  {_resolved}\n"
                    + f"  title: {_matched_title}\n"
                    + "Call vault_delete_note(note_id="
                    + f"\"{_resolved}\") NOW. Do NOT call any other "
                    + "tool first. Do NOT pass confirm_token. After "
                    + "the tool returns ``ok: true``, reply briefly "
                    + "in the user's language confirming the title "
                    + "that was deleted.\n"
                    + "──── END DELETE TARGET ────\n"
                )
                log.info(
                    "agent_loop.delete_gate_resolved",
                    user_id=user_id,
                    target=_delete_target_text[:80],
                    slug=_resolved,
                )
            elif _ambig:
                # Ambiguous match — surface the candidates and let the
                # model ask the user which one to delete. No forced
                # tool call.
                _candidates = "\n".join(
                    f"  - slug: {s}, title: {t}" for s, t in _ambig[:8]
                )
                system_prompt = (
                    system_prompt
                    + "\n──── DELETE TARGET AMBIGUOUS ────\n"
                    + f"User asked to delete «{_delete_target_text}» "
                    + "but several live notes match:\n"
                    + _candidates
                    + "\nAsk the user to specify the exact slug. Do "
                    + "NOT delete anything until they reply with one "
                    + "specific slug.\n"
                    + "──── END ────\n"
                )
                log.info(
                    "agent_loop.delete_gate_ambiguous",
                    user_id=user_id,
                    candidates=len(_ambig),
                )
            else:
                # No live note matches the requested target — tell the
                # user honestly instead of pretending to delete.
                system_prompt = (
                    system_prompt
                    + "\n──── DELETE TARGET NOT FOUND ────\n"
                    + f"User asked to delete «{_delete_target_text}» "
                    + "but NO live note with that slug or title "
                    + "exists for this user. Tell them honestly that "
                    + "the note was not found. Do NOT call "
                    + "vault_delete_note. Do NOT claim a deletion.\n"
                    + "──── END ────\n"
                )
                log.info(
                    "agent_loop.delete_gate_no_match",
                    user_id=user_id,
                    target=_delete_target_text[:80],
                )

    # 2026-04-26 — vault create / update / append / move intent gates.
    # Same pattern as the delete gate: when an unambiguous CRUD intent
    # is matched in the user message, force ``tool_choice`` on iter 1
    # to the corresponding vault tool, optionally pre-resolving an
    # existing-note slug for update/append/move. The model still picks
    # tool arguments — but it can no longer reply with chat text
    # instead of invoking the tool, which was the root failure mode
    # for the abliterated chat model on long-history admin sessions.
    _vault_op_force: str | None = None
    _vault_op_pinned_slug: str | None = None
    _vault_op_pinned_folder: str | None = None
    _registered_names_after_filter = {
        t.get("function", {}).get("name")
        for t in (tools or [])
        if t.get("type") == "function"
    }

    # create — only force the tool when the user supplied content
    # after «заметку» (e.g. «Создай заметку Тест»). Bare-create
    # («Создай заметку.») goes through the BARE CREATE ASK
    # directive above and intentionally leaves ``tool_choice=auto``
    # so the model can ask the user for title/body/folder.
    if (
        _vault_op_force is None
        and not _bare_vault_create
        and "vault_create_note" in _registered_names_after_filter
    ):
        _create_payload = _vault_create_intent_payload(user_message)
        if _create_payload:
            _vault_op_force = "create"
            log.info(
                "agent_loop.vault_create_gate_applied",
                user_id=user_id,
                payload_chars=len(_create_payload),
            )

    # update / append / move — need slug pre-resolution for safety.
    async def _resolve_existing(target_text: str) -> str | None:
        if vault_context is None or not target_text:
            return None
        try:
            live = await vault_context.list_active_notes(limit=200)
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "agent_loop.crud_gate_list_failed",
                user_id=user_id,
                error=str(exc),
            )
            return None
        slug, _ambig = _resolve_delete_candidate(target_text, live)
        return slug

    if (
        _vault_op_force is None
        and "vault_update_note" in _registered_names_after_filter
    ):
        _upd_target = _vault_update_intent_target(user_message)
        if _upd_target:
            _vault_op_force = "update"
            _slug = await _resolve_existing(_upd_target)
            if _slug:
                _vault_op_pinned_slug = _slug
                log.info(
                    "agent_loop.vault_update_gate_applied",
                    user_id=user_id,
                    slug=_slug,
                )
            else:
                log.info(
                    "agent_loop.vault_update_gate_unresolved",
                    user_id=user_id,
                    target=_upd_target[:80],
                )

    if (
        _vault_op_force is None
        and "vault_append_note" in _registered_names_after_filter
    ):
        _app_target = _vault_append_intent_target(user_message)
        if _app_target:
            _vault_op_force = "append"
            _slug = await _resolve_existing(_app_target)
            if _slug:
                _vault_op_pinned_slug = _slug
                log.info(
                    "agent_loop.vault_append_gate_applied",
                    user_id=user_id,
                    slug=_slug,
                )

    if (
        _vault_op_force is None
        and "vault_move_note" in _registered_names_after_filter
    ):
        _mv = _vault_move_intent_target(user_message)
        if _mv:
            _mv_name, _mv_folder = _mv
            _vault_op_force = "move"
            _vault_op_pinned_folder = _mv_folder
            _slug = await _resolve_existing(_mv_name)
            if _slug:
                _vault_op_pinned_slug = _slug
                log.info(
                    "agent_loop.vault_move_gate_applied",
                    user_id=user_id,
                    slug=_slug,
                    folder=_mv_folder,
                )

    # Phase E.20 — deterministic planner pre-pass for orchestration-
    # shaped queries. The abliterated reasoning model never voluntarily
    # picks ``spawn_subagent`` under ``tool_choice="auto"``; the
    # subagent-dormancy investigation recommended planning IN CODE
    # rather than asking the model to choose. When the user message
    # matches the orchestration heuristic AND subagents are enabled
    # for this caller, run the planner synchronously and inject its
    # JSON plan into the system prompt as a directive. The main
    # iteration loop then EXECUTES the plan with its own tools instead
    # of being asked to delegate. Failures are swallowed — the loop
    # falls through to the legacy "model chooses whether to plan" path.
    if enable_subagents and _looks_like_orchestration(user_message):
        # Phase G.1 — surface planner subagent invocation in the
        # Telegram UI. The ``plan`` phase already exists in
        # streaming._PROGRESS_LABELS as "🧠 Планирую…" — reusing it
        # so the user sees the same status header that the coder
        # pipeline uses when it pre-plans a multi-step build. Without
        # this emit, a 10-second planner round-trip looked like a
        # frozen «Анализирую…» prompt to the user.
        await _emit("plan")
        try:
            plan_result = await run_subagent(
                subagent_type="planner",
                task=user_message,
                api_key=api_key,
            )
            if plan_result.success and plan_result.output:
                plan_block = (
                    "\n──── EXECUTION PLAN (from planner subagent) ────\n"
                    + plan_result.output.strip()
                    + "\n──── END PLAN ────\n"
                    + "Read this plan as a directive: execute each "
                    + "step with your available tools, then synthesise "
                    + "the final answer. Briefly tell the user up "
                    + "front: 'Планирую → шаг 1/N → ... → синтез'.\n"
                )
                system_prompt = f"{system_prompt}\n{plan_block}"
                log.info(
                    "agent_loop.planner_pre_pass_applied",
                    user_id=user_id,
                    plan_chars=len(plan_result.output),
                    iterations=plan_result.iterations_used,
                )
            else:
                log.info(
                    "agent_loop.planner_pre_pass_skipped",
                    user_id=user_id,
                    reason="planner_no_output",
                    error=plan_result.error,
                )
        except Exception as exc:  # noqa: BLE001 — non-fatal pre-pass
            log.warning(
                "agent_loop.planner_pre_pass_failed",
                user_id=user_id,
                error=str(exc),
            )
        # Reset phase header to «analyzing» before the main iteration
        # loop kicks in — otherwise the «Планирую…» header would
        # linger across the first LLM turn even though planning is
        # done. Subsequent _emit("searching") / _emit("running") /
        # etc. inside the loop will replace it as needed.
        await _emit("analyzing")

    # Phase F.2 — sliding-window-with-rolling-summary compaction.
    # Replaces older messages with a single condensed
    # ``──── PRIOR CONVERSATION SUMMARY ────`` system block + last
    # 6 messages verbatim. The summary is updated incrementally
    # (existing_summary + dropped_messages → new_summary) by
    # ``kus-chat`` (cheap auxiliary, RU+EN native, ~16K context),
    # cached in Redis 7-day TTL.
    #
    # Triggers at 6,000 tokens — 60% of an 8K effective working
    # budget after subtracting the system prompt (~17K chars =
    # ~4,250 tokens at cl100k_base) and tool schemas. This is the
    # 2026 industry consensus (LangGraph SummarizationNode,
    # LlamaIndex ChatSummaryMemoryBuffer, OpenAI Realtime cookbook,
    # Anthropic compact_20260112 default trigger) — see
    # docs/investigations/2026-04-26/conversation-summary-research-2026-04-27.md
    # for the full citation list.
    #
    # Applies to ALL tiers (free / pro / zeroclaw / enterprise /
    # admin). Summarizer is a local kus-chat call (zero marginal
    # cost) so even free tier benefits from compaction without any
    # paid API hit; enterprise / admin with max_history=500
    # benefit the most because they hit the trigger most often.
    #
    # Failures degrade gracefully — on any summarizer error, the
    # compactor returns the original history unchanged and the
    # legacy hard-truncate safety net below kicks in.
    _summary_block_for_system = ""
    if history:
        try:
            from kycai.chat.summarizer import compact_history as _compact_history

            _compacted = await _compact_history(
                redis,
                _extract_tid(user_id),
                history,
                api_key=api_key,
                settings=settings,
            )
            if _compacted is not history and _compacted:
                first = _compacted[0] if _compacted else {}
                if (
                    first.get("role") == "system"
                    and "PRIOR CONVERSATION SUMMARY" in (first.get("content") or "")
                ):
                    # Qwen chat template only allows a single system
                    # turn at position 0 — append the summary block to
                    # the leading system_prompt rather than emit a
                    # second system message.
                    _summary_block_for_system = "\n" + first["content"]
                    history = _compacted[1:]
                else:
                    history = _compacted
        except Exception as exc:  # noqa: BLE001 — never break the chat turn
            log.warning(
                "agent_loop.compact_history_failed",
                user_id=user_id,
                error=str(exc),
            )

    # 2026-04-26 — hard cap on history fed to the LLM. Kept as a
    # SAFETY NET for the case the Phase F.2 compactor returned the
    # original history (failure / under-threshold + max_history
    # plan still over 30). The admin tier plan allows up to 500
    # stored messages; without this cap the model starts copying
    # the pattern of past hallucinated successes.
    _MAX_HISTORY_MSGS = 30
    if history and len(history) > _MAX_HISTORY_MSGS:
        log.info(
            "agent_loop.history_truncated",
            user_id=user_id,
            original=len(history),
            kept=_MAX_HISTORY_MSGS,
        )
        history = history[-_MAX_HISTORY_MSGS:]

    messages: list[dict[str, Any]] = [
        {
            "role": "system",
            "content": system_prompt + _summary_block_for_system,
        }
    ]
    if history:
        messages.extend(history)
    messages.append({"role": "user", "content": user_message})

    # Sampling + LiteLLM client (reuses Phase 5.1 tenancy cache).
    # SAMPLING.by_role already bakes in the model name ("kus-reasoning" or
    # "kus-coder"), so we read it back rather than passing our own — avoids
    # the "multiple values for keyword argument 'model'" collision.
    kwargs = SAMPLING.by_role(role).to_openai_kwargs()
    # ``role="auto"`` borrows chat sampling but must hit the LiteLLM
    # virtual model so the complexity router gets to pick the tier.
    # Without this override, by_role's chat fallback bakes in
    # ``model="kus-chat"`` and bypasses the router.
    if role == "auto":
        kwargs["model"] = _ROLE_TO_MODEL["auto"]
    kwargs["extra_body"] = _extra_body_with_user(user_id, kwargs.get("extra_body"))
    client, _fallback = _resolve_client(api_key)
    model_name = kwargs.get("model", _ROLE_TO_MODEL[role])

    # Defensive diagnostic: if force_tool_use is on and speculative
    # decoding ever comes back (vLLM#38106 — tool_choice=required + MTP
    # on Qwen NVFP4 breaks decoding), a grep on this log line will
    # correlate the outage to this call path.
    if force_tool_use:
        log.info("agent_loop.force_tool_use_enabled", model=model_name, user_id=user_id)

    tool_urls: list[tuple[str, str]] = []  # accumulated across iterations for L4
    tools_used = False
    tool_names_used: set[str] = set()  # Phase 5.4 — which tools actually ran
    # 2026-04-26 — track vault tools that returned ok (status != "error",
    # no top-level "error" key). Used by the post-loop honesty pass to
    # detect fabricated «создана / удалена / переименована» claims.
    vault_success_tools: set[str] = set()
    # 2026-04-27 — extended honesty tracking: any non-vault tool that
    # returned without an error this turn lands here. Consumed by the
    # post-loop ``detect_action_lie`` pass in ``kycai.agents.honesty``
    # so claims like "отправил файл" / "сохранил в облако" /
    # "запустил скрипт" can be checked against the actual tool history.
    tools_succeeded: set[str] = set()
    final_content = ""
    # Phase 6B.0 Mode A — weather short-circuit. After a successful
    # weather_fetch, the next iteration is forced to tool_choice="none"
    # so the model synthesizes the answer from the weather JSON instead
    # of chaining web_search over the city name and mixing in news noise.
    force_synthesis_next = False
    # Phase 6B.0 Mode B — quota-exhausted refuse. When any tool call
    # returns quota_exceeded AND no fetch/weather has produced verified
    # data yet, short-circuit with a deterministic refusal to prevent
    # fabrication from stale snippets or prior knowledge.
    quota_denied_any = False
    fetched_ok = False
    # Phase 6B.0 Mode C — per-call dedup. The model sometimes loops on
    # near-identical web_search queries or refetches the same URL when
    # the first result didn't yield a number it liked. Without dedup
    # the 10-iteration budget gets chewed through with no new info,
    # ending at _TIMEOUT_MESSAGE. Returning a synthetic duplicate_call
    # error tells the model to stop retrying and synthesize.
    seen_search_queries: set[str] = set()
    seen_fetch_urls: set[str] = set()
    # 2026-04-26 — generic per-turn dedup of (tool_name, args_json).
    # Catches the abliterated chat model's habit of looping on
    # micro_ls/micro_status/cloud_list with identical args after a
    # successful first call returns nothing useful from its
    # perspective. Without this, the loop chews the 15-iteration
    # budget on no-op calls and the user gets «не удалось
    # завершить...».
    seen_tool_calls: set[tuple[str, str]] = set()

    # Phase E.18 — per-turn (per user message) cap on search/fetch tool
    # calls. Bounds the cost of a single LLM turn that loops on
    # web_search even after our dedup tracker tells it to stop. Distinct
    # from the daily quota: a user with unlimited daily cap can still
    # only fire ``_TURN_TOOL_CAP`` web_searches in one turn.
    _TURN_TOOL_CAP = 5
    turn_search_calls = 0
    turn_fetch_calls = 0

    # 2026-04-26 storage-intent gate — resolved once, applied on iter 1.
    # Gate only fires if the target tool is actually registered in
    # ``tools`` (free-tier users have cloud_* stripped; first-time
    # users may not have vault_list_notes wired).
    _storage_force = _storage_intent(user_message)
    if _storage_force is not None:
        _gate_target = "cloud_list" if _storage_force == "cloud" else "vault_list_notes"
        _registered = {
            t.get("function", {}).get("name")
            for t in (tools or [])
            if t.get("type") == "function"
        }
        if _gate_target not in _registered:
            _storage_force = None

    # Phase F.1 — cloud delete-intent gate. Mirror of the vault
    # ``_delete_force`` gate above. Empirically (2026-04-27 bad.bat
    # report) the abliterated reasoning model emits a phantom «Удалил X
    # из облака» plain-text without firing ``cloud_delete`` when prior
    # turns claimed the deletion already. The Phase E.16 / E.22 / E.20
    # investigations established this as the dominant failure mode —
    # soft prompt rules don't beat conversation-history poisoning on
    # this model. Fix is mechanical force on iteration 1.
    _cloud_delete_force = _is_cloud_delete_intent(user_message)
    if _cloud_delete_force:
        _registered_names = {
            t.get("function", {}).get("name")
            for t in (tools or [])
            if t.get("type") == "function"
        }
        if "cloud_delete" not in _registered_names:
            _cloud_delete_force = False

    # Phase F.2 — micro / sandbox intent gate. Bot bug 2026-04-27 17:41:
    # «закинь оба файла в микро и запусти» got an entirely fabricated
    # response (✅ скопирован, ✅ Результаты работы, ✅ график построен)
    # without firing a single micro_* / cloud_read tool_call. Same
    # mechanical fix as the cloud_delete force: pin tool_choice on
    # iter 1 so the model can't reply with text alone.
    _micro_force_tool = _micro_intent_tool(user_message)
    if _micro_force_tool:
        _registered_names = {
            t.get("function", {}).get("name")
            for t in (tools or [])
            if t.get("type") == "function"
        }
        if _micro_force_tool not in _registered_names:
            _micro_force_tool = None

    iteration = 0
    for iteration in range(1, max_iterations + 1):
        if force_synthesis_next:
            tool_choice: Any = "none"
        elif iteration == 1 and _storage_force == "cloud":
            tool_choice = {
                "type": "function",
                "function": {"name": "cloud_list"},
            }
        elif iteration == 1 and _storage_force == "vault":
            tool_choice = {
                "type": "function",
                "function": {"name": "vault_list_notes"},
            }
        elif iteration == 1 and _delete_force:
            tool_choice = {
                "type": "function",
                "function": {"name": "vault_delete_note"},
            }
        elif iteration == 1 and _cloud_delete_force:
            # Phase F.1 — same mechanical force as vault delete, on
            # the cloud surface. Routes «удали X из облака» / «delete
            # X from cloud» / «очисти облако» straight to cloud_delete.
            tool_choice = {
                "type": "function",
                "function": {"name": "cloud_delete"},
            }
        elif iteration == 1 and _micro_force_tool is not None:
            # Phase F.2 — micro/sandbox intent gate. «закинь X в
            # микро» → force ``cloud_read`` to start the cross-
            # surface chain; «запусти X» → force ``micro_run``.
            tool_choice = {
                "type": "function",
                "function": {"name": _micro_force_tool},
            }
        elif iteration == 1 and _vault_op_force == "create":
            tool_choice = {
                "type": "function",
                "function": {"name": "vault_create_note"},
            }
        elif iteration == 1 and _vault_op_force == "update":
            tool_choice = {
                "type": "function",
                "function": {"name": "vault_update_note"},
            }
        elif iteration == 1 and _vault_op_force == "append":
            tool_choice = {
                "type": "function",
                "function": {"name": "vault_append_note"},
            }
        elif iteration == 1 and _vault_op_force == "move":
            tool_choice = {
                "type": "function",
                "function": {"name": "vault_move_note"},
            }
        elif force_tool_use and not tools_used:
            # 2026-04-26 — keep ``required`` across iterations until
            # the model has actually invoked at least one tool. The
            # old ``iteration == 1`` guard let the model emit plain
            # text on iter 2+ in execute / search-required scenarios
            # and the turn ended without ever doing the requested
            # work (e.g. «Запусти X.py с файлом Y.csv» — model
            # answered with a plan paragraph and never called
            # ``cloud_read`` / ``micro_run``). Once any tool fires,
            # ``tools_used = True`` and we fall through to ``auto``
            # so the model can synthesise the final answer.
            tool_choice = "required"
        else:
            tool_choice = "auto"

        try:
            # 2026-04-26 — diagnostic line. One per iteration. Logs
            # the model name, tool count, the names actually sent,
            # and tool_choice. Searchable as ``agent_loop.llm_request``
            # in proxy/bot logs to confirm what the LLM physically
            # sees — used to debug «model never calls vault_*» reports.
            try:
                _tool_names = [
                    t.get("function", {}).get("name", "?")
                    for t in (tools or [])
                    if t.get("type") == "function"
                ]
            except Exception:  # noqa: BLE001
                _tool_names = []
            log.info(
                "agent_loop.llm_request",
                user_id=user_id,
                iteration=iteration,
                model=model_name,
                role=role,
                tool_count=len(_tool_names),
                tools=_tool_names,
                tool_choice=tool_choice if isinstance(tool_choice, str)
                    else (tool_choice.get("function", {}).get("name", "?")
                          if isinstance(tool_choice, dict) else "?"),
                msg_count=len(messages),
                last_user_chars=len(user_message),
            )
            if delta_cb is not None:
                # Streaming path — forward content deltas to the UI as they
                # arrive. Tool-call deltas are accumulated index-keyed;
                # OpenAI stream format splits function name + arguments
                # across multiple chunks (name arrives once, arguments come
                # as a JSON string split arbitrarily).
                stream = await client.chat.completions.create(
                    messages=messages,
                    tools=tools,
                    tool_choice=tool_choice,
                    user=user_id,
                    stream=True,
                    **kwargs,
                )
                accum_content = ""
                accum_tc: dict[int, dict[str, Any]] = {}
                # Fallback tool-call suppression: once the model emits a
                # `<tool_call` opening token as plain content (parser
                # mismatch on the server), stop forwarding further deltas
                # to the UI. The post-stream pass below will extract the
                # tool calls from accum_content. A few stray chars may
                # have already been sent — acceptable trade-off vs. full
                # syntax dump.
                suppress_py_tool_stream = False
                async for chunk in stream:
                    choices = getattr(chunk, "choices", None) or []
                    if not choices:
                        continue
                    delta = choices[0].delta
                    if getattr(delta, "content", None):
                        prev_accum = accum_content
                        accum_content += delta.content
                        if not suppress_py_tool_stream:
                            tc_at = accum_content.find("<tool_call")
                            fn_at = accum_content.find("<function=")
                            marker_at = min(
                                (p for p in (tc_at, fn_at) if p != -1),
                                default=-1,
                            )
                            if marker_at != -1:
                                suppress_py_tool_stream = True
                                # Forward the tail of the stream that
                                # sits *before* the opening tag, if any.
                                head_end = marker_at
                                already_sent = len(prev_accum)
                                if head_end > already_sent:
                                    try:
                                        await delta_cb(
                                            accum_content[
                                                already_sent:head_end
                                            ]
                                        )
                                    except Exception as cb_exc:  # noqa: BLE001
                                        log.debug(
                                            "agent_loop.delta_cb_failed",
                                            error=str(cb_exc),
                                        )
                            else:
                                try:
                                    await delta_cb(delta.content)
                                except Exception as cb_exc:  # noqa: BLE001
                                    log.debug(
                                        "agent_loop.delta_cb_failed",
                                        error=str(cb_exc),
                                    )
                    for tc_delta in getattr(delta, "tool_calls", None) or []:
                        idx = getattr(tc_delta, "index", 0) or 0
                        slot = accum_tc.setdefault(
                            idx, {"id": "", "name": "", "arguments": ""}
                        )
                        if getattr(tc_delta, "id", None):
                            slot["id"] = tc_delta.id
                        fn = getattr(tc_delta, "function", None)
                        if fn is not None:
                            if getattr(fn, "name", None):
                                slot["name"] = fn.name
                            if getattr(fn, "arguments", None):
                                slot["arguments"] += fn.arguments
                tool_calls_objs = [
                    _ToolCallProxy(s["id"], s["name"], s["arguments"])
                    for s in (accum_tc[i] for i in sorted(accum_tc))
                    if s["name"]
                ]
                # Fallback: parse pythonic-XML tool calls embedded in
                # content when the server-side parser returned them as
                # plain text (see _parse_pythonic_tool_calls docstring).
                fallback_content = accum_content
                if not tool_calls_objs and accum_content:
                    fallback_content, fallback_calls = (
                        _parse_pythonic_tool_calls(accum_content)
                    )
                    if fallback_calls:
                        log.info(
                            "agent_loop.pythonic_tool_call_fallback",
                            count=len(fallback_calls),
                            names=[c.function.name for c in fallback_calls],
                        )
                        tool_calls_objs = fallback_calls
                if not tool_calls_objs:
                    final_content = accum_content
                    break
                # Tool iteration — build a synthetic msg-like container so
                # the existing tool-execution code below can reuse tc.id /
                # tc.function.{name,arguments} attribute access.
                msg = _MessageProxy(
                    content=fallback_content or None,
                    tool_calls=tool_calls_objs,
                )
            else:
                resp = await client.chat.completions.create(
                    messages=messages,
                    tools=tools,
                    tool_choice=tool_choice,
                    user=user_id,
                    **kwargs,
                )
                try:
                    msg = resp.choices[0].message
                except (AttributeError, IndexError) as exc:
                    log.warning(
                        "agent_loop.malformed_llm_response", error=str(exc)
                    )
                    return _GENERIC_LLM_FAILURE
                if not getattr(msg, "tool_calls", None):
                    # Fallback parser for pythonic-XML tool calls
                    # surfaced as plain content.
                    raw = msg.content or ""
                    if raw:
                        cleaned, fb_calls = _parse_pythonic_tool_calls(raw)
                        if fb_calls:
                            log.info(
                                "agent_loop.pythonic_tool_call_fallback",
                                count=len(fb_calls),
                                names=[c.function.name for c in fb_calls],
                            )
                            msg = _MessageProxy(
                                content=cleaned or None,
                                tool_calls=fb_calls,
                            )
                    if not getattr(msg, "tool_calls", None):
                        final_content = msg.content or ""
                        break
        except Exception as exc:
            if _is_budget_error(exc):
                # Transport-agnostic: let the handler own the user-facing text.
                raise BudgetExceededError(str(exc)) from exc
            log.warning(
                "agent_loop.llm_call_failed",
                iteration=iteration,
                query_hash=_query_hash(user_message),
                error=str(exc),
            )
            return _GENERIC_LLM_FAILURE

        tools_used = True
        # Assistant message MUST preserve content as None (not "") when
        # tool_calls are present. Strict OpenAI-compat providers (incl.
        # some Qwen templates) treat "" differently from null; see
        # Vercel AI SDK #12389, goose #6717.
        messages.append(
            {
                "role": "assistant",
                "content": msg.content,  # may be None — keep as-is
                "tool_calls": [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.function.name,
                            "arguments": tc.function.arguments,
                        },
                    }
                    for tc in msg.tool_calls
                ],
            }
        )

        # Execute each tool call sequentially.
        for tc in msg.tool_calls:
            name = tc.function.name
            tool_names_used.add(name)
            # Emit progress marker for UI (OpenClaw progress mode).
            if name == "web_search":
                await _emit("searching")
            elif name == "web_fetch":
                await _emit("fetching")
            elif name == "weather_fetch":
                await _emit("weather")
            parsed = _safe_json_parse(tc.function.arguments or "")
            if parsed is None:
                result: dict[str, Any] = {"error": "malformed_tool_arguments"}
            elif name == "web_search" and (
                q_key := (parsed.get("query") or "").strip().lower()
            ) in seen_search_queries:
                result = {
                    "error": "duplicate_call",
                    "detail": (
                        "Already searched this query in a previous turn — "
                        "use prior results or try a materially different query."
                    ),
                }
                log.info(
                    "agent_loop.dedup_search",
                    user_id=user_id,
                    query_hash=_query_hash(user_message),
                )
            elif name == "web_fetch" and (
                u_key := (parsed.get("url") or "").rstrip("/").lower()
            ) in seen_fetch_urls:
                result = {
                    "error": "duplicate_call",
                    "detail": (
                        "Already fetched this URL in a previous turn — "
                        "use the prior content or fetch a different URL."
                    ),
                }
                log.info(
                    "agent_loop.dedup_fetch",
                    user_id=user_id,
                    query_hash=_query_hash(user_message),
                )
            elif (
                name.startswith(("micro_", "cloud_"))
                and (
                    _generic_key := (
                        name,
                        json.dumps(
                            parsed, sort_keys=True, ensure_ascii=False
                        )[:500],
                    )
                ) in seen_tool_calls
            ):
                result = {
                    "error": "duplicate_call",
                    "detail": (
                        f"Already invoked {name} with these exact args "
                        "earlier this turn. Move on to the next step "
                        "in the workflow (cloud_read → micro_write → "
                        "micro_run → micro_ls → final answer) or pick "
                        "different args. Don't repeat the same call."
                    ),
                }
                log.info(
                    "agent_loop.dedup_tool_call",
                    user_id=user_id,
                    tool=name,
                    args_preview=str(parsed)[:120],
                )
            else:
                if name == "web_search":
                    seen_search_queries.add(
                        (parsed.get("query") or "").strip().lower()
                    )
                elif name == "web_fetch":
                    seen_fetch_urls.add((parsed.get("url") or "").rstrip("/").lower())
                if name.startswith(("micro_", "cloud_")):
                    seen_tool_calls.add(
                        (
                            name,
                            json.dumps(
                                parsed, sort_keys=True, ensure_ascii=False
                            )[:500],
                        )
                    )
                # 2026-04-26 — diagnostic: every tool dispatch with a
                # short arg preview. Searchable as
                # ``agent_loop.tool_dispatched`` to debug «model
                # called X but it didn't help» loops.
                log.info(
                    "agent_loop.tool_dispatched",
                    user_id=user_id,
                    iteration=iteration,
                    tool=name,
                    args_preview=str(parsed)[:200],
                )
                if name.startswith("vault_") and vault_context is not None:
                    # 2026-04-26 delete-intent gate — when the user
                    # message resolved to a single canonical slug,
                    # override whatever the model passed so a hallucinated
                    # note_id (title text, similar slug, etc.) cannot
                    # delete the wrong note. The slug is already pinned
                    # to this user's live notes.
                    if (
                        name == "vault_delete_note"
                        and iteration == 1
                        and _delete_force
                        and _delete_target_slug
                    ):
                        if parsed.get("note_id") != _delete_target_slug:
                            log.info(
                                "agent_loop.delete_gate_override_note_id",
                                user_id=user_id,
                                model_arg=str(parsed.get("note_id"))[:80],
                                pinned_slug=_delete_target_slug,
                            )
                        parsed = {**parsed, "note_id": _delete_target_slug}
                        parsed.pop("confirm_token", None)
                    # 2026-04-26 — CRUD intent gates: pin slug / folder
                    # for update / append / move when pre-resolved.
                    if (
                        iteration == 1
                        and _vault_op_pinned_slug
                        and name in (
                            "vault_update_note",
                            "vault_append_note",
                            "vault_move_note",
                        )
                    ):
                        if parsed.get("note_id") != _vault_op_pinned_slug:
                            log.info(
                                "agent_loop.crud_gate_override_note_id",
                                user_id=user_id,
                                tool=name,
                                model_arg=str(parsed.get("note_id"))[:80],
                                pinned_slug=_vault_op_pinned_slug,
                            )
                        parsed = {**parsed, "note_id": _vault_op_pinned_slug}
                    if (
                        iteration == 1
                        and name == "vault_move_note"
                        and _vault_op_pinned_folder
                    ):
                        parsed = {
                            **parsed,
                            "folder": _vault_op_pinned_folder,
                        }
                    result = await vault_context.execute(name, parsed)
                    if (
                        isinstance(result, dict)
                        and "error" not in result
                        and result.get("status") != "error"
                    ):
                        vault_success_tools.add(name)
                        tools_succeeded.add(name)
                elif name == "spawn_subagent":
                    # Phase C.0 — defense in depth: re-verify the canary
                    # gate even though get_all_tools only surfaced the
                    # schema when enabled. A model that somehow guesses
                    # the tool name without a schema still gets denied.
                    if not enable_subagents:
                        result = {"error": "subagent_disabled"}
                    else:
                        sub_type = parsed.get("subagent_type")
                        sub_task = parsed.get("task")
                        if (
                            not isinstance(sub_type, str)
                            or not isinstance(sub_task, str)
                            or not sub_task.strip()
                        ):
                            result = {"error": "invalid_arguments"}
                        else:
                            sa = await run_subagent(
                                subagent_type=sub_type,
                                task=sub_task,
                                api_key=api_key,
                            )
                            result = {
                                "success": sa.success,
                                "output": sa.output,
                                "metadata": {
                                    "iterations": sa.iterations_used,
                                    "tokens_in": sa.tokens_in,
                                    "tokens_out": sa.tokens_out,
                                    "latency_ms": sa.latency_ms,
                                },
                                "error": sa.error,
                            }
                else:
                    # Phase E.18 — per-turn cap on search / fetch family.
                    # Bounds a runaway turn that keeps issuing web_search
                    # even after dedup. Daily quota still applies on top.
                    if name == "web_search" and turn_search_calls >= _TURN_TOOL_CAP:
                        result = {
                            "error": "quota_exceeded",
                            "detail": (
                                f"per-turn search cap "
                                f"({_TURN_TOOL_CAP}) reached"
                            ),
                        }
                    elif (
                        name in ("web_fetch", "weather_fetch", "build_file")
                        and turn_fetch_calls >= _TURN_TOOL_CAP
                    ):
                        result = {
                            "error": "quota_exceeded",
                            "detail": (
                                f"per-turn fetch cap "
                                f"({_TURN_TOOL_CAP}) reached"
                            ),
                        }
                    else:
                        executor = TOOL_EXECUTORS.get(name)
                        if executor is None:
                            result = {"error": "unknown_tool"}
                        else:
                            if name == "web_search":
                                turn_search_calls += 1
                            elif name in ("web_fetch", "weather_fetch", "build_file"):
                                turn_fetch_calls += 1
                            # 2026-04-26 — heartbeat for slow exec
                            # tools. ``micro_run`` and ``sandbox_exec``
                            # can block for minutes (pip install on
                            # 0.25-CPU sandbox + heavy compute). The
                            # Telegram bubble freezes during that
                            # time and the user thinks the bot died.
                            # Side task fires ``progress_cb('running')``
                            # every 5 seconds so StreamingEditor pings
                            # the typewriter header and Telegram shows
                            # the typing-indicator above the chat.
                            _hb_tools = {
                                "micro_run", "sandbox_exec",
                            }
                            _hb_task: asyncio.Task[None] | None = None
                            if (
                                name in _hb_tools
                                and progress_cb is not None
                            ):
                                async def _heartbeat() -> None:
                                    while True:
                                        try:
                                            await asyncio.sleep(5)
                                        except asyncio.CancelledError:
                                            return
                                        try:
                                            await progress_cb("running")
                                        except Exception:  # noqa: BLE001
                                            pass

                                _hb_task = asyncio.create_task(
                                    _heartbeat()
                                )
                            try:
                                result = await executor(
                                    parsed,
                                    user_id=user_id,
                                    redis=redis,
                                    session_factory=session_factory,
                                    settings=settings,
                                    plan=plan,
                                )
                            finally:
                                if _hb_task is not None:
                                    _hb_task.cancel()
                                    try:
                                        await _hb_task
                                    except asyncio.CancelledError:
                                        pass
                                    except Exception:  # noqa: BLE001
                                        pass

                            # Honesty tracking — any tool that returned
                            # without an error counts as "actually
                            # happened". The post-loop ``detect_action_lie``
                            # pass uses this to short-circuit fabricated
                            # «отправил / сохранил / запустил» claims.
                            if (
                                isinstance(result, dict)
                                and "error" not in result
                                and result.get("status") != "error"
                            ):
                                tools_succeeded.add(name)

            # Layer 4 of the infrastructure-disclosure defence — sanitise
            # micro_run / sandbox_* tool outputs BEFORE the model sees
            # them. ``ip addr`` / ``hostname -A`` / ``cat /etc/hosts``
            # would otherwise surface real internal IPs and container
            # names into the LLM's context, where the model can quote
            # them verbatim regardless of the system-prompt directive.
            if name in ("micro_run", "sandbox_exec", "sandbox_run") and isinstance(
                result, dict
            ):
                from kycai.agents.infra_filter import redact_infra

                for k in ("stdout", "stderr", "output", "result"):
                    v = result.get(k)
                    if isinstance(v, str) and v:
                        scrubbed, fired = redact_infra(v)
                        if fired:
                            log.info(
                                "agent_loop.tool_output_scrubbed",
                                user_id=user_id,
                                tool=name,
                                field=k,
                                categories=sorted(fired),
                            )
                            result = {**result, k: scrubbed}

            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "content": json.dumps(result, ensure_ascii=False),
                }
            )

            # 2026-04-26 — tell the streaming editor that a tool
            # boundary has just passed. The editor will reset its
            # current bubble so the next chunk of assistant prose
            # REPLACES the previous intermediate status text instead
            # of accumulating new bubbles. Cosmetic UX fix; safe to
            # ignore on errors.
            if progress_cb is not None:
                try:
                    await progress_cb("tool_boundary")
                except Exception:  # noqa: BLE001
                    pass

            # 2026-04-26 — vault_delete_note honesty injection.
            # The two-step delete flow returns ``confirm_token`` (no
            # ok=true) on the first call. The model frequently
            # ignores this and tells the user «удалена» anyway. We
            # inject an explicit system reminder so the next
            # iteration sees the actual state, and we track the
            # pending state for a post-loop honesty check.
            if (
                name == "vault_delete_note"
                and isinstance(result, dict)
                and result.get("confirm_token")
                and not result.get("ok")
            ):
                _pending_delete_note = result.get("note_id") or result.get("slug") or "?"
                messages.append(
                    {
                        "role": "system",
                        "content": (
                            f"HARD FACT: vault_delete_note returned a "
                            f"confirm_token for note_id={_pending_delete_note}. "
                            f"THE NOTE IS NOT DELETED YET. To actually "
                            f"delete it, you MUST call vault_delete_note "
                            f"again in this same turn with the SAME "
                            f"note_id AND the confirm_token from the "
                            f"previous result. If you cannot or will not "
                            f"do that, ask the user to confirm — do NOT "
                            f"claim the note is deleted."
                        ),
                    }
                )

            # 2026-04-26 — vault_list_notes early-return.
            # The chat model consistently re-renders the result as a
            # markdown table even when the tool produces a verbatim
            # ``formatted_text`` block matching /note list. If the
            # caller's intent was an unambiguous «list my notes»
            # query, we accept the tool's pre-rendered output as the
            # final answer and short-circuit the synthesis pass —
            # the model would only mangle it. The ``vault`` intent
            # gate already forced this exact tool on iter 1, so the
            # short-circuit happens at most once per turn.
            if (
                name == "vault_list_notes"
                and _storage_intent_kind == "vault"
                and isinstance(result, dict)
                and isinstance(result.get("formatted_text"), str)
                and result["formatted_text"].strip()
            ):
                final_content = result["formatted_text"]
                if delta_cb is not None:
                    try:
                        await delta_cb(final_content)
                    except Exception:  # noqa: BLE001
                        pass
                return final_content

            # Mode B tracking.
            if result.get("error") == "quota_exceeded":
                quota_denied_any = True
            elif name in ("web_fetch", "weather_fetch") and "error" not in result:
                fetched_ok = True

            # Accumulate URLs for L4 Sources auto-inject. Phase 5.5:
            # search-engine query URLs and tracking params are stripped
            # so the final Sources block stays clean content citations.
            if name == "web_search" and isinstance(result.get("results"), list):
                for r in result["results"]:
                    title = r.get("title") or ""
                    url = r.get("url") or ""
                    if url and not _is_search_url(url):
                        tool_urls.append((title, _strip_tracking(url)))
            elif name == "web_fetch" and result.get("url"):
                u = result["url"]
                if not _is_search_url(u):
                    tool_urls.append(("", _strip_tracking(u)))
            elif name == "weather_fetch" and result.get("source_url"):
                src = result["source_url"]
                loc = result.get("location") or "weather"
                tool_urls.append((f"{loc} (weather)", src))
                # Mode A short-circuit: weather_fetch succeeded on a
                # weather-intent query → synthesize on the next turn.
                if weather and "error" not in result:
                    force_synthesis_next = True
                    log.info(
                        "agent_loop.weather_short_circuit",
                        user_id=user_id,
                        location=loc,
                        query_hash=_query_hash(user_message),
                    )

        # Mode B short-circuit: quota denied + no verified data → refuse.
        if quota_denied_any and not fetched_ok:
            log.warning(
                "agent_loop.quota_exhausted_no_fetch",
                user_id=user_id,
                query_hash=_query_hash(user_message),
                iteration=iteration,
            )
            return _QUOTA_EXHAUSTED_MESSAGE
    else:
        # ``for..else`` — ran max_iterations without break. Defensive.
        observe_agent_iterations(iteration)
        log.warning(
            "agent_loop.max_iterations_reached",
            iterations=iteration,
            query_hash=_query_hash(user_message),
        )
        return _TIMEOUT_MESSAGE

    observe_agent_iterations(iteration)
    await _emit("synthesizing")

    # ── L4: post-processing safety nets ─────────────────────────────────
    # Phase 5.4: empty-content guard — if tools ran but the LLM returned no
    # prose (max_tokens consumed on thinking, or mid-loop budget hit that
    # got caught later), first try a synthesis retry with tool_choice="none"
    # so the model MUST write text from the tool results already in
    # ``messages``. Only after that still fails do we fall back to an
    # honest retry hint.
    if tools_used and not final_content.strip():
        # Walk the assistant turns backwards — the last iteration may
        # have carried partial content that just wasn't bound to
        # ``final_content`` because it was followed by a tool call.
        for _m in reversed(messages):
            if _m.get("role") == "assistant" and (_m.get("content") or "").strip():
                final_content = _m["content"]
                break

    if tools_used and not final_content.strip():
        log.info(
            "agent_loop.synthesis_retry",
            user_id=user_id,
            query_hash=_query_hash(user_message),
            tools=list(tool_names_used),
        )
        try:
            retry_resp = await client.chat.completions.create(
                messages=messages,
                tools=tools,
                tool_choice="none",
                user=user_id,
                **kwargs,
            )
            retry_msg = retry_resp.choices[0].message
            final_content = (getattr(retry_msg, "content", None) or "").strip()
        except Exception as _retry_exc:  # noqa: BLE001
            # Budget errors MUST propagate — the extra synthesis call
            # still consumes tokens, and the caller owns the user-facing
            # budget message. Swallowing it here would both hide the
            # 402 from accounting and let the user get a free answer
            # after exhausting quota.
            if _is_budget_error(_retry_exc):
                raise BudgetExceededError(str(_retry_exc)) from _retry_exc
            log.warning(
                "agent_loop.synthesis_retry_failed",
                user_id=user_id,
                query_hash=_query_hash(user_message),
                error=str(_retry_exc),
            )

    if tools_used and not final_content.strip():
        log.warning(
            "agent_loop.empty_content_with_tools",
            user_id=user_id,
            query_hash=_query_hash(user_message),
            tools=list(tool_names_used),
        )
        return (
            "⚠️ Модель не сформировала ответ, хотя инструменты сработали. "
            "Попробуйте переформулировать запрос или повторить через минуту."
        )

    # 2026-04-27 — only auto-inject Sources URLs that the LLM
    # actually referenced in the body. Operator chat audit caught
    # the prior unconditional dump leaking irrelevant search hits
    # ("крек" → search backend returned Chinese C++/make Q&A from
    # zhihu, those URLs landed in a Sources footer the LLM never
    # cited). Filter URLs by domain match against final_content so
    # only URLs the model actually paraphrased survive into Sources.
    if tools_used and tool_urls and not _SOURCES_HEADING_RE.search(final_content):
        from urllib.parse import urlparse

        body_lower = final_content.lower()
        cited: list[tuple[str, str]] = []
        for title, url in tool_urls:
            url_l = url.lower()
            # Direct URL substring match
            if url_l in body_lower:
                cited.append((title, url))
                continue
            # Domain substring match (covers paraphrase cases where
            # the LLM cited "согласно zhihu.com" without pasting the
            # full URL).
            try:
                domain = urlparse(url).netloc.lower()
            except Exception:
                domain = ""
            if domain and len(domain) > 4 and domain in body_lower:
                cited.append((title, url))
        if cited:
            final_content = (
                f"{final_content.rstrip()}\n\n"
                f"{_render_sources_block(cited)}"
            )
        else:
            log.info(
                "agent_loop.sources_dropped_unreferenced",
                user_id=user_id,
                tool_url_count=len(tool_urls),
                preview=final_content[:160],
            )

    if assess.signal == "strong_yes" and not tools_used:
        inc_search_missed()
        log.warning(
            "agent_loop.strong_yes_no_search",
            user_id=user_id,
            query_hash=_query_hash(user_message),
            reason=assess.reason,
        )

    # Phase 5.4 — a strong_yes run that called web_search but never web_fetch
    # is a signal that the two-step pattern is failing (the whole reason 5.4
    # exists). System prompt is the enforcement channel; this counter lights
    # up the dashboard when prompt drift regresses the behaviour.
    if (
        assess.signal == "strong_yes"
        and "web_search" in tool_names_used
        and "web_fetch" not in tool_names_used
    ):
        inc_search_without_fetch()
        log.info(
            "agent_loop.search_without_fetch",
            user_id=user_id,
            query_hash=_query_hash(user_message),
            reason=assess.reason,
        )

    # 2026-04-26 — narrow bare-create honesty finalizer. The
    # BARE CREATE NOTE ASK directive injected into the system prompt
    # earlier this turn tells the model to reply with a question for
    # title + body + folder. Empirically the abliterated chat model
    # ignores the directive ~30% of the time and emits «✅ создал»
    # without ever calling ``vault_create_note``. When that happens,
    # rewrite the model's reply into a deterministic friendly ask
    # so the user is never told a note was created when none was.
    # Scope is intentionally tight: only fires on bare-create turns
    # where the model neither succeeded with the tool nor produced
    # an explicit follow-up question — anything else is left alone.
    if (
        _bare_vault_create
        and "vault_create_note" not in vault_success_tools
        and final_content
        and _BARE_CREATE_LIE_RE.search(final_content)
        and "?" not in final_content
    ):
        log.warning(
            "agent_loop.bare_create_lie_rewritten",
            user_id=user_id,
            preview=final_content[:120],
        )
        final_content = (
            "Окей, давайте создадим заметку. Подскажите, пожалуйста:\n"
            "  • как назвать (заголовок)?\n"
            "  • какое содержимое?\n"
            "  • в какую папку положить? (необязательно — "
            "по умолчанию inbox)\n\n"
            "Можно одним сообщением: первая строка — заголовок, "
            "остальное — текст; в конце добавьте «папка: <имя>», "
            "если хотите конкретную."
        )

    # Phase F.3 — guided-JSON synthesis on the reasoning lane.
    #
    # When enabled, replace the just-produced ``final_content`` with a
    # structured-output call: model emits a SynthesisOutput JSON whose
    # outcome_lines.cite_tool is enum-constrained to the tools that
    # actually succeeded this turn (xgrammar enforces this at the
    # decoder). On any failure (vLLM error, malformed JSON, every
    # outcome dropped by validator), we fall through to the legacy
    # free-form path + honesty regex below — graceful degradation.
    #
    # Phase F.5 2026-04-27 — skip synthesis on read-only-only turns
    # (``cloud_list``, ``cloud_read``, ``web_search``, etc.). Those
    # ran no mutation, so any «fabrication» the model could produce
    # is bounded to wrong description of read content — much smaller
    # blast radius than fake delete/write/run claims, and the latency
    # tax of an extra LLM call per «покажи моё облако» / «найди X»
    # turn is not worth it. Mutating tools still trigger synthesis.
    #
    # See ``docs/plans/guided-synthesis.md`` for design rationale.
    _guided_replaced = False
    _guided_settings = get_settings()
    _mutating_tools_succeeded = tools_succeeded & _MUTATING_TOOL_NAMES
    if (
        _guided_settings.guided_synthesis_enabled
        and role == "reasoning"
        and _mutating_tools_succeeded
        and final_content
    ):
        from kycai.agents.synthesis_runner import run_guided_synthesis

        guided_result = await run_guided_synthesis(
            client=client,
            base_kwargs=kwargs,
            messages=messages,
            succeeded_tools=sorted(tools_succeeded),
            user_id=user_id,
        )
        if guided_result is not None:
            new_text, _debug = guided_result
            final_content = new_text
            _guided_replaced = True

    # 2026-04-27 — broad anti-hallucination guard. The vault honesty
    # passes above only catch CRUD-on-notes lies. This catches the
    # other four families the operator hit in the 2026-04-27 chain:
    # "I see the photo" with no photo input, "I sent the file" with
    # no build_file dispatch, "saved to cloud" with no cloud_*
    # dispatch, "I ran the script" with no micro_run / sandbox_exec.
    # See ``kycai.agents.honesty.detect_action_lie`` for category
    # patterns + honest fallback texts.
    #
    # When guided synthesis succeeded above, outcome_lines have already
    # been structurally validated against tools_succeeded — skip this
    # regex pass to avoid double-rewriting on a clean structured reply.
    if final_content and not _guided_replaced:
        from kycai.agents.honesty import detect_action_lie

        lie = detect_action_lie(final_content, user_message, tools_succeeded)
        if lie is not None:
            category, fallback = lie
            log.warning(
                "agent_loop.action_lie_rewritten",
                user_id=user_id,
                category=category,
                preview=final_content[:200],
                tools_succeeded=sorted(tools_succeeded),
            )
            final_content = fallback

    # Layer 3 of the infrastructure-disclosure defence (see
    # kycai.agents.infra_filter). The system-prompt directive
    # (Layer 2) is bypassable on the abliterated model; this is the
    # output-side belt. Two thresholds:
    #   • ≥2 categories fired → wholesale refusal, the model is
    #     volunteering an architecture description and a Swiss-cheese
    #     redacted version still leaks intent.
    #   • exactly 1 category → keep the message but with [REDACTED]
    #     in place of the offending tokens. Less alarming and
    #     preserves substantive content around the leak.
    if final_content:
        from kycai.agents.infra_filter import (
            REFUSAL_TEMPLATE as _INFRA_REFUSAL,
            redact_infra,
        )

        scrubbed, fired = redact_infra(final_content)
        if fired:
            if len(fired) >= 2:
                log.warning(
                    "agent_loop.infra_leak_blocked_wholesale",
                    user_id=user_id,
                    categories=sorted(fired),
                    preview=final_content[:200],
                )
                final_content = _INFRA_REFUSAL
            else:
                log.warning(
                    "agent_loop.infra_leak_redacted",
                    user_id=user_id,
                    categories=sorted(fired),
                    preview=final_content[:200],
                )
                final_content = scrubbed

    await _emit("done")
    return final_content
