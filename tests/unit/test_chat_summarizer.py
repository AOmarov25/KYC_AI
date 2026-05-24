"""Phase F.2 — chat summarizer tests.

Pin the contract of the sliding-window-with-rolling-summary
compactor: when to trigger, how to anchor the verbatim window on
a user message, what to cache in Redis, and graceful degradation
on any summarizer failure.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kycai.chat.summarizer import (
    RECENT_KEEP,
    SUMMARY_TOKEN_BUDGET,
    SUMMARY_TRIGGER_TOKENS,
    _build_summarizer_messages,
    _count_messages_tokens,
    _count_tokens,
    _format_messages_for_summary,
    clear_summary,
    compact_history,
)
from tests.fake_redis import FakeRedis


TID = 1234567


@pytest.fixture
def redis() -> FakeRedis:
    return FakeRedis()


# ── token counting ──────────────────────────────────────────────────────


def test_count_tokens_empty_returns_zero():
    assert _count_tokens("") == 0


def test_count_tokens_english_short():
    n = _count_tokens("Hello world")
    assert 1 <= n <= 5  # tiktoken cl100k_base typically 2-3


def test_count_tokens_russian_higher_than_word_count():
    """Cyrillic on cl100k_base uses multi-byte encodings; 4-word
    Russian phrase tokens count is typically > 4."""
    n = _count_tokens("Привет мир — как дела?")
    assert n > 4


def test_count_messages_tokens_includes_overhead():
    """Each message contributes a small per-message overhead beyond
    the raw content tokens (role tags + separators). Verify the
    aggregated count is strictly greater than the sum of content
    tokens alone."""
    msgs = [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "hi"},
    ]
    raw = _count_tokens("hello") + _count_tokens("hi")
    total = _count_messages_tokens(msgs)
    assert total > raw  # overhead applied
    assert total >= raw + 8  # 4 tokens overhead per message


# ── prompt assembly ─────────────────────────────────────────────────────


def test_build_summarizer_messages_first_compaction_no_existing():
    msgs = _build_summarizer_messages(
        existing_summary="",
        dropped_messages=[
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "hi"},
        ],
        budget_tokens=200,
    )
    assert len(msgs) == 2
    assert msgs[0]["role"] == "system"
    assert "GOALS" in msgs[0]["content"]
    assert "PREFERENCES" in msgs[0]["content"]
    assert "DECISIONS" in msgs[0]["content"]
    assert "STATE" in msgs[0]["content"]
    assert "OPEN TASKS" in msgs[0]["content"]
    assert "OPEN QUESTIONS" in msgs[0]["content"]
    assert msgs[1]["role"] == "user"
    assert "first compaction" in msgs[1]["content"]
    assert "[user]" in msgs[1]["content"]


def test_build_summarizer_messages_incremental_includes_existing():
    msgs = _build_summarizer_messages(
        existing_summary="GOALS — fix bug X",
        dropped_messages=[{"role": "user", "content": "now also fix Y"}],
        budget_tokens=200,
    )
    user_content = msgs[1]["content"]
    assert "EXISTING ROLLING SUMMARY" in user_content
    assert "GOALS — fix bug X" in user_content
    assert "first compaction" not in user_content


def test_format_messages_for_summary_drops_tool_and_system_turns():
    """Only user / assistant turns make it into the summary input.
    System / tool noise pollutes the summary."""
    out = _format_messages_for_summary([
        {"role": "system", "content": "you are kycai"},
        {"role": "user", "content": "hello"},
        {"role": "tool", "content": '{"result": "ok"}'},
        {"role": "assistant", "content": "hi"},
    ])
    assert "[user]" in out
    assert "[assistant]" in out
    assert "[system]" not in out
    assert "[tool]" not in out


def test_format_messages_truncates_oversized_messages():
    long = "x" * 5000
    out = _format_messages_for_summary([
        {"role": "user", "content": long},
    ])
    assert "[…truncated]" in out
    assert len(out) < 1500  # well under the original 5000


# ── compact_history — under-threshold passthrough ────────────────────────


async def test_compact_history_under_threshold_returns_original(redis):
    """History below the trigger token count must be returned
    verbatim. Same reference, no summarizer call."""
    history = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "hello"},
    ] * 3  # 6 short messages, way under 6,000 tokens

    out = await compact_history(redis, TID, history)
    assert out is history


async def test_compact_history_no_tid_returns_original(redis):
    """No tid → no per-user state to cache → don't compact."""
    history = [{"role": "user", "content": "x"}] * 200
    out = await compact_history(redis, None, history)
    assert out is history


async def test_compact_history_empty_returns_original(redis):
    out = await compact_history(redis, TID, [])
    assert out == []


# ── compact_history — over-threshold compaction ──────────────────────────


def _make_long_history(n: int = 50) -> list[dict[str, Any]]:
    """Build a history that crosses the 6K-token trigger.

    Repetitive single chars compress aggressively in cl100k_base
    (run-length-style merges in BPE), so use varied lorem-ipsum-
    style content to actually consume tokens. ~70 distinct words
    per message × 50 messages comfortably crosses 6,000 tokens.
    """
    words = (
        "the quick brown fox jumps over the lazy dog and runs through "
        "the green meadow filled with wildflowers under a bright "
        "summer sky while birds chirp melodiously and a gentle "
        "breeze carries the sweet fragrance of blooming roses across "
        "the valley reaching the distant mountains where snow caps "
        "glisten in the morning sun "
    )
    out: list[dict[str, Any]] = []
    for i in range(n):
        role = "user" if i % 2 == 0 else "assistant"
        out.append({"role": role, "content": f"{words} (#{i})"})
    return out


async def test_compact_history_over_threshold_calls_summarizer(redis):
    """Long history → summarizer invoked → output is short."""
    history = _make_long_history(110)
    assert _count_messages_tokens(history) > SUMMARY_TRIGGER_TOKENS

    fake_completion = MagicMock()
    fake_completion.choices = [
        MagicMock(message=MagicMock(content="GOALS — testing\nSTATE — N/A"))
    ]

    fake_client = MagicMock()
    fake_client.chat.completions.create = AsyncMock(return_value=fake_completion)

    with patch(
        "kycai.chat.summarizer._resolve_client",
        return_value=(fake_client, False),
    ):
        out = await compact_history(redis, TID, history, api_key="sk-test")

    # Summarizer must have been invoked exactly once.
    fake_client.chat.completions.create.assert_awaited_once()

    # Output should be short: 1 system summary + RECENT_KEEP recent msgs.
    assert len(out) <= RECENT_KEEP + 1
    # Leading system message is the prior-conversation summary.
    assert out[0]["role"] == "system"
    assert "PRIOR CONVERSATION SUMMARY" in out[0]["content"]
    assert "GOALS — testing" in out[0]["content"]
    # Last message must be the most recent original message.
    assert out[-1]["content"] == history[-1]["content"]


async def test_compact_history_caches_summary_in_redis(redis):
    """Subsequent calls reuse the cached summary as ``existing_summary``
    in the incremental update prompt."""
    history = _make_long_history(110)

    # First call seeds the cache with one summary.
    fake_completion_1 = MagicMock()
    fake_completion_1.choices = [
        MagicMock(message=MagicMock(content="V1 SUMMARY"))
    ]
    fake_client = MagicMock()
    fake_client.chat.completions.create = AsyncMock(return_value=fake_completion_1)

    with patch(
        "kycai.chat.summarizer._resolve_client",
        return_value=(fake_client, False),
    ):
        await compact_history(redis, TID, history, api_key="sk-test")

    # Verify Redis got the v1 summary.
    cached = await redis.get(f"chat:summary:{TID}")
    if isinstance(cached, bytes):
        cached = cached.decode()
    assert cached == "V1 SUMMARY"

    # Second call should pass the cached summary into the prompt.
    fake_completion_2 = MagicMock()
    fake_completion_2.choices = [
        MagicMock(message=MagicMock(content="V2 SUMMARY (incremental)"))
    ]
    fake_client.chat.completions.create = AsyncMock(return_value=fake_completion_2)

    with patch(
        "kycai.chat.summarizer._resolve_client",
        return_value=(fake_client, False),
    ):
        await compact_history(redis, TID, history, api_key="sk-test")

    # Inspect the second call's prompt — it must contain the v1 summary.
    second_call_kwargs = fake_client.chat.completions.create.await_args.kwargs
    user_msg = second_call_kwargs["messages"][1]["content"]
    assert "V1 SUMMARY" in user_msg
    assert "first compaction" not in user_msg


async def test_compact_history_summarizer_failure_returns_original(redis):
    """Summarizer raises → compactor swallows → original history
    returned. The chat turn must NEVER break because of summarizer
    failure."""
    history = _make_long_history(110)

    fake_client = MagicMock()
    fake_client.chat.completions.create = AsyncMock(
        side_effect=RuntimeError("upstream timeout")
    )
    with patch(
        "kycai.chat.summarizer._resolve_client",
        return_value=(fake_client, False),
    ):
        out = await compact_history(redis, TID, history, api_key="sk-test")

    assert out is history  # unchanged on failure


async def test_compact_history_empty_summary_returns_original(redis):
    history = _make_long_history(110)

    fake_completion = MagicMock()
    fake_completion.choices = [MagicMock(message=MagicMock(content=""))]
    fake_client = MagicMock()
    fake_client.chat.completions.create = AsyncMock(return_value=fake_completion)

    with patch(
        "kycai.chat.summarizer._resolve_client",
        return_value=(fake_client, False),
    ):
        out = await compact_history(redis, TID, history, api_key="sk-test")

    assert out is history


async def test_compact_history_anchors_recent_window_on_user_message(redis):
    """LlamaIndex safeguard — the verbatim block must START on a user
    message. If history[-RECENT_KEEP] is an assistant turn, the
    compactor walks forward until it finds a user turn."""
    # Build history where the recent_keep window WOULD start on assistant
    history = _make_long_history(110)
    # Force last RECENT_KEEP messages to start on assistant:
    # if RECENT_KEEP=6 and we want history[-6] to be assistant, len=50
    # → index 44 must be assistant. Index 44 = even → user → make it odd.
    # Simplest: insert one extra message at position -RECENT_KEEP.
    insertion = {"role": "assistant", "content": "extra-asst"}
    history.insert(len(history) - RECENT_KEEP, insertion)

    fake_completion = MagicMock()
    fake_completion.choices = [MagicMock(message=MagicMock(content="X"))]
    fake_client = MagicMock()
    fake_client.chat.completions.create = AsyncMock(return_value=fake_completion)

    with patch(
        "kycai.chat.summarizer._resolve_client",
        return_value=(fake_client, False),
    ):
        out = await compact_history(redis, TID, history, api_key="sk-test")

    # The first non-system message in `out` must be a user turn.
    non_system = [m for m in out if m.get("role") != "system"]
    assert non_system, "compacted output had no non-system messages"
    assert non_system[0]["role"] == "user"


# ── clear_summary ─────────────────────────────────────────────────────


async def test_clear_summary_drops_redis_key(redis):
    await redis.set(f"chat:summary:{TID}", "stuff")
    await clear_summary(redis, TID)
    cached = await redis.get(f"chat:summary:{TID}")
    assert cached is None or cached == ""


async def test_clear_summary_handles_missing_redis_gracefully():
    """Must not raise even when redis is None."""
    await clear_summary(None, TID)  # should be a no-op
