"""Phase F.2 — sliding-window-with-rolling-summary memory compactor.

Replaces hard-truncation history (just keeping last N messages and
dropping the rest) with the 2026 industry-standard pattern:

  rolling_summary + last_N_messages_verbatim

When the loaded history's token count exceeds a threshold, the older
prefix is fed to a cheap auxiliary LLM (``kus-chat``, local) together
with the previous rolling summary to produce a new rolling summary.
The compacted history sent to the main reasoning model is then:

  [{role: "system", content: "──── PRIOR CONVERSATION SUMMARY ────\n…"},
   *last_N_messages]

Industry references and concrete numbers used here are documented in
``docs/investigations/2026-04-26/conversation-summary-research-2026-04-27.md``.
Briefly:

  - Trigger:       ~60-70% of effective context. We use 6,000 tokens
                   (LangGraph / LlamaIndex / OpenAI Realtime cookbook
                   converge on this band for 8-32K context backends).
  - Recent window: 6 messages (~3 user / 3 assistant pairs). Always
                   start the verbatim block on a user message
                   (LlamaIndex safeguard).
  - Summary cap:   1,200 tokens. Re-compact if it itself overflows
                   (Anthropic ``pause_after_compaction`` hook).
  - Model:         ``kus-chat`` — already warm on Alex2 llama.cpp,
                   16K context, RU+EN native, fast. Cheap auxiliary
                   pattern (OpenAI Realtime cookbook uses gpt-4o-mini
                   for the summarization call, not the main model).
  - Prompt:        labelled-sections template (GOALS / PREFERENCES /
                   DECISIONS / STATE / OPEN TASKS / OPEN QUESTIONS),
                   "in the same language(s) as the user", with explicit
                   incremental update slot (existing_summary +
                   dropped_messages → new_summary). Synthesised from
                   Anthropic compact_20260112, Claude Code's checklist,
                   and LangChain's incremental update prompt.

Persistence is Redis-only for the MVP (durable Postgres column on
``user_chats.rolling_summary`` is a Phase F.2.1 follow-up — the
infrastructure is here, the schema migration is not).

Failures degrade gracefully: any exception in the compactor returns
the original history unchanged. The chat turn must never break
because the summarizer didn't.

Applies to ALL tiers — free / pro / zeroclaw / enterprise / admin.
The summarization itself runs on local kus-chat (zero marginal cost),
so token savings benefit every user uniformly. Free tier with
max_history=20 rarely triggers compaction; enterprise / admin with
max_history=500 hits compaction regularly and saves the most
prompt tokens.
"""

from __future__ import annotations

import json
import time
from typing import Any, Optional

import structlog

from kycai.config.settings import Settings, get_settings
from kycai.llm.lite_client import _resolve_client

log = structlog.get_logger(__name__)


# ── tunables ───────────────────────────────────────────────────────────────

# Token budget that triggers compaction. 6,000 = 60% of an 8K effective
# working budget after subtracting the system prompt (~17K chars =
# ~4,250 tokens at cl100k_base) and tool schemas (~1,000-2,000 tokens).
# Conservative on purpose — quality of long-context recall ("context
# rot" / "lost-in-the-middle") degrades long before the hard limit.
SUMMARY_TRIGGER_TOKENS: int = int(
    # Read at module import so tests can override before the first call.
    # Falls back to 6_000 when unset.
    __import__("os").environ.get("CHAT_SUMMARY_TRIGGER_TOKENS", "6000")
)

# How many of the most recent messages are kept verbatim. 2-6 is the
# industry sweet spot; we use 6 because our chat-style workload
# benefits from one more turn-pair than tool-using agents need.
RECENT_KEEP: int = int(
    __import__("os").environ.get("CHAT_SUMMARY_RECENT_KEEP", "6")
)

# Hard ceiling for the rolling summary itself. When the summary text
# crosses this we re-compact (feed summary back through the same
# prompt with budget=1000, getting a tighter version). Mirrors
# Anthropic's pause_after_compaction hook.
SUMMARY_TOKEN_BUDGET: int = int(
    __import__("os").environ.get("CHAT_SUMMARY_TOKEN_BUDGET", "1200")
)
SUMMARY_TOKEN_HARD_CAP: int = int(
    __import__("os").environ.get("CHAT_SUMMARY_TOKEN_HARD_CAP", "1500")
)

# Redis TTL for the cached rolling summary (seconds). 7 days matches
# AWS reference architecture and LangGraph Redis checkpointer default.
SUMMARY_REDIS_TTL_SECONDS: int = 7 * 24 * 3600

# Summarizer model alias. ``kus-chat`` is Qwen3.6 Heretic GGUF on
# Alex2 — already warm, no additional VRAM cost. Override for tests
# via the env var.
SUMMARIZER_MODEL: str = __import__("os").environ.get(
    "CHAT_SUMMARY_MODEL", "kus-chat"
)


# ── token counting ─────────────────────────────────────────────────────────
#
# Use tiktoken cl100k_base for consistency with vault/chunker.py.
# This is the GPT-3.5/4 tokenizer; it under-counts Russian Qwen3 BPE
# by ~10-30% but the direction is safe (we trigger compaction
# slightly earlier than strictly necessary). Fallback to a
# word-count heuristic on import failure.

try:
    import tiktoken

    _TOKENIZER = tiktoken.get_encoding("cl100k_base")

    def _count_tokens(text: str) -> int:
        return len(_TOKENIZER.encode(text or ""))

except ImportError:  # pragma: no cover — exercised only when tiktoken absent
    _TOKENIZER = None  # type: ignore[assignment]

    def _count_tokens(text: str) -> int:
        return max(1, int(len((text or "").split()) * 1.3))


def _count_messages_tokens(messages: list[dict[str, Any]]) -> int:
    """Tally tokens across an OpenAI-style messages list, accounting
    for per-message overhead (role tags, separators).

    OpenAI's reference: each message contributes a ~4-token overhead
    plus the content tokens. We round up.
    """
    total = 0
    for msg in messages or []:
        content = msg.get("content")
        if isinstance(content, str):
            total += _count_tokens(content) + 4
        elif isinstance(content, list):
            # multimodal — only sum text parts for budget purposes
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text":
                    total += _count_tokens(part.get("text", "")) + 4
    return total


# ── prompt template ────────────────────────────────────────────────────────

_SUMMARIZER_SYSTEM_PROMPT = (
    "You are condensing a chat between a user and an assistant so "
    "the assistant can continue the conversation later without "
    "seeing the raw transcript. You will be given the previous "
    "rolling summary (may be empty) and the messages that are about "
    "to be dropped from context.\n"
    "\n"
    "Produce an updated rolling summary in the SAME language(s) as "
    "the user, using these labelled sections. SKIP a section "
    "entirely if it has no content for it. Omit small talk, "
    "greetings, and clarifications that have already been resolved.\n"
    "\n"
    "GOALS — what the user is trying to achieve, in their own words.\n"
    "PREFERENCES — stated likes/dislikes, style, tone, format choices.\n"
    "DECISIONS — concrete choices already made, not to be revisited.\n"
    "STATE — names, IDs, file paths, URLs, numbers, dates, code "
    "symbols the user has mentioned and may refer back to.\n"
    "OPEN TASKS — anything pending or promised; mark blocking items.\n"
    "OPEN QUESTIONS — anything the assistant asked that the user has "
    "not answered.\n"
    "\n"
    "Hard limits:\n"
    "  • Keep the result under {budget} tokens (~{budget_chars} chars).\n"
    "  • Do not invent facts. If a fact is uncertain, prefix it with "
    "'UNVERIFIED:'.\n"
    "  • Do not repeat the rolling summary verbatim — fold the new "
    "messages into it incrementally.\n"
    "  • Output ONLY the labelled-sections summary. No preamble, no "
    "epilogue, no markdown headings other than the section names.\n"
)


def _build_summarizer_messages(
    *,
    existing_summary: str,
    dropped_messages: list[dict[str, Any]],
    budget_tokens: int,
) -> list[dict[str, str]]:
    """Build the (system, user) pair for the summarizer call."""
    transcript = _format_messages_for_summary(dropped_messages)
    system = _SUMMARIZER_SYSTEM_PROMPT.format(
        budget=budget_tokens,
        budget_chars=budget_tokens * 4,  # rough, for the model's reading
    )
    user_parts = []
    if existing_summary:
        user_parts.append(
            "EXISTING ROLLING SUMMARY:\n" + existing_summary.strip()
        )
    else:
        user_parts.append("EXISTING ROLLING SUMMARY: (none — first compaction)")
    user_parts.append(
        "\nMESSAGES BEING DROPPED FROM CONTEXT (oldest first):\n" + transcript
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": "\n\n".join(user_parts)},
    ]


def _format_messages_for_summary(
    messages: list[dict[str, Any]], *, max_per_message_chars: int = 800
) -> str:
    """Format messages as a flat transcript for the summarizer.

    Long individual messages are truncated to ``max_per_message_chars``
    so a single oversized assistant turn doesn't dominate the
    summarizer's input. The summarizer doesn't need every byte —
    it needs the gist + state to update its rolling summary.
    """
    out: list[str] = []
    for msg in messages:
        role = msg.get("role", "?")
        content = msg.get("content")
        if isinstance(content, list):
            content = " ".join(
                p.get("text", "") for p in content
                if isinstance(p, dict) and p.get("type") == "text"
            )
        if not isinstance(content, str):
            content = ""
        content = content.strip()
        if len(content) > max_per_message_chars:
            content = content[:max_per_message_chars] + "[…truncated]"
        if not content:
            continue
        # Skip system / tool messages — only summarize user/assistant
        # turns. Tool noise pollutes the summary.
        if role not in {"user", "assistant"}:
            continue
        out.append(f"[{role}]\n{content}")
    return "\n\n".join(out)


# ── Redis state ────────────────────────────────────────────────────────────


def _summary_key(tid: int) -> str:
    return f"chat:summary:{tid}"


async def _load_summary(redis: Any, tid: int) -> str:
    """Return the cached rolling summary for *tid*, or empty string."""
    if redis is None:
        return ""
    try:
        raw = await redis.get(_summary_key(tid))
    except Exception as exc:  # noqa: BLE001
        log.warning("summary.load.redis_unreachable", tid=tid, error=str(exc))
        return ""
    if not raw:
        return ""
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    return raw


async def _save_summary(redis: Any, tid: int, summary: str) -> None:
    """Persist the rolling summary in Redis with TTL. Best-effort."""
    if redis is None or not summary:
        return
    try:
        await redis.set(
            _summary_key(tid), summary, ex=SUMMARY_REDIS_TTL_SECONDS
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("summary.save.redis_unreachable", tid=tid, error=str(exc))


async def clear_summary(redis: Any, tid: int) -> None:
    """Drop the cached summary for *tid*. Called by ``/chat new``,
    ``/forget``, or topic-shift handlers."""
    if redis is None:
        return
    try:
        await redis.delete(_summary_key(tid))
    except Exception as exc:  # noqa: BLE001
        log.warning("summary.clear.redis_unreachable", tid=tid, error=str(exc))


# ── public API ─────────────────────────────────────────────────────────────


async def compact_history(
    redis: Any,
    tid: int | None,
    history: list[dict[str, Any]],
    *,
    api_key: str | None = None,
    settings: Optional[Settings] = None,
    trigger_tokens: int = SUMMARY_TRIGGER_TOKENS,
    recent_keep: int = RECENT_KEEP,
    summary_budget: int = SUMMARY_TOKEN_BUDGET,
) -> list[dict[str, Any]]:
    """Phase F.2 — compact *history* via the rolling-summary pattern.

    Returns the original history unchanged when:
      - ``tid`` is None (no per-user state to cache against)
      - the history fits under ``trigger_tokens``
      - the summarizer call fails for any reason

    Otherwise returns a compacted list of the form:

      [{"role": "system", "content": "──── PRIOR CONVERSATION SUMMARY ────\\n<summary>"},
       *history[-recent_keep:]]

    The system summary message is injected as the FIRST message —
    callers that build their own system prompt should append the
    summary block to their leading system content rather than
    inserting a second system turn (Qwen chat template only allows
    one system message at position 0). See ``handle_tooled_conversation``
    in agent_loop.py for the exact integration pattern.

    All errors are logged and swallowed; the function never raises
    — a chat turn must not break because of summarizer failure.
    """
    if not history or tid is None:
        return history

    msg_tokens = _count_messages_tokens(history)
    if msg_tokens <= trigger_tokens:
        log.debug(
            "summary.under_threshold",
            tid=tid,
            tokens=msg_tokens,
            trigger=trigger_tokens,
        )
        return history

    # Anchor the verbatim window on a user message — LlamaIndex
    # safeguard. If history[-recent_keep] is an assistant turn, walk
    # forward until we hit a user turn (or fall through to keeping
    # everything if no user turn exists in the tail).
    keep_from = max(0, len(history) - recent_keep)
    while keep_from < len(history) and history[keep_from].get("role") != "user":
        keep_from += 1
    if keep_from >= len(history):
        # Edge case: tail had no user message. Keep tail as-is, skip
        # compaction (would lose context with no anchor).
        log.warning(
            "summary.no_user_anchor_in_tail",
            tid=tid,
            history_len=len(history),
        )
        return history

    dropped = history[:keep_from]
    recent = history[keep_from:]
    if not dropped:
        return history

    existing_summary = await _load_summary(redis, tid)

    new_summary, ok = await _run_summarizer(
        existing_summary=existing_summary,
        dropped_messages=dropped,
        budget_tokens=summary_budget,
        api_key=api_key,
        settings=settings,
        tid=tid,
    )
    if not ok or not new_summary:
        log.warning(
            "summary.summarizer_failed_returning_original",
            tid=tid,
            dropped=len(dropped),
            history_len=len(history),
        )
        return history

    # Re-compact-the-summary if it itself blew the hard cap (rare).
    summary_tokens = _count_tokens(new_summary)
    if summary_tokens > SUMMARY_TOKEN_HARD_CAP:
        log.info(
            "summary.recompacting_oversized",
            tid=tid,
            tokens=summary_tokens,
            cap=SUMMARY_TOKEN_HARD_CAP,
        )
        recompacted, ok2 = await _run_summarizer(
            existing_summary="",
            dropped_messages=[
                {"role": "assistant", "content": new_summary}
            ],
            budget_tokens=int(summary_budget * 0.8),
            api_key=api_key,
            settings=settings,
            tid=tid,
        )
        if ok2 and recompacted:
            new_summary = recompacted
            summary_tokens = _count_tokens(new_summary)

    await _save_summary(redis, tid, new_summary)

    # Build the compacted output. The summary system message is a
    # SECOND-class system message — agent_loop.py merges it into its
    # leading system prompt rather than emitting two system turns
    # (Qwen chat-template constraint).
    compacted: list[dict[str, Any]] = [
        {
            "role": "system",
            "content": (
                "──── PRIOR CONVERSATION SUMMARY ────\n"
                + new_summary.strip()
                + "\n──── END SUMMARY ────"
            ),
        },
        *recent,
    ]

    log.info(
        "summary.compacted",
        tid=tid,
        history_in=len(history),
        history_out=len(compacted),
        tokens_in=msg_tokens,
        tokens_summary=summary_tokens,
        tokens_out=_count_messages_tokens(compacted),
        dropped=len(dropped),
        kept=len(recent),
    )
    return compacted


async def _run_summarizer(
    *,
    existing_summary: str,
    dropped_messages: list[dict[str, Any]],
    budget_tokens: int,
    api_key: str | None,
    settings: Optional[Settings],
    tid: int | None,
) -> tuple[str, bool]:
    """Call the summarizer model and return ``(text, ok)``.

    ``ok=False`` is returned (with empty text) for any failure mode —
    network error, budget rejection, empty response, parse error.
    The caller must NOT raise; chat turns continue with un-compacted
    history when this fails.
    """
    if not dropped_messages:
        return "", False

    s = settings or get_settings()
    client, used_master = _resolve_client(api_key, s)

    messages = _build_summarizer_messages(
        existing_summary=existing_summary,
        dropped_messages=dropped_messages,
        budget_tokens=budget_tokens,
    )

    started = time.monotonic()
    try:
        resp = await client.chat.completions.create(
            model=SUMMARIZER_MODEL,
            messages=messages,
            max_tokens=int(budget_tokens * 1.2),  # small headroom over the soft target
            temperature=0.3,  # deterministic enough for state extraction
            stream=False,
        )
    except Exception as exc:  # noqa: BLE001 — never break the chat turn
        log.warning(
            "summary.llm_failed",
            tid=tid,
            model=SUMMARIZER_MODEL,
            elapsed_ms=int((time.monotonic() - started) * 1000),
            error=str(exc)[:200],
        )
        return "", False

    try:
        text = (resp.choices[0].message.content or "").strip()
    except (IndexError, AttributeError) as exc:
        log.warning(
            "summary.parse_failed",
            tid=tid,
            error=str(exc),
        )
        return "", False

    if not text:
        log.warning("summary.empty_response", tid=tid, model=SUMMARIZER_MODEL)
        return "", False

    log.info(
        "summary.generated",
        tid=tid,
        model=SUMMARIZER_MODEL,
        used_master=used_master,
        elapsed_ms=int((time.monotonic() - started) * 1000),
        existing_chars=len(existing_summary),
        dropped_count=len(dropped_messages),
        out_chars=len(text),
        out_tokens_est=_count_tokens(text),
    )
    return text, True


__all__ = [
    "RECENT_KEEP",
    "SUMMARIZER_MODEL",
    "SUMMARY_TOKEN_BUDGET",
    "SUMMARY_TOKEN_HARD_CAP",
    "SUMMARY_TRIGGER_TOKENS",
    "clear_summary",
    "compact_history",
]
