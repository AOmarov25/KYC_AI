"""Tooled-streaming path + StreamingEditor UX tests.

Covers:

* Agent loop delta accumulation for tool calls that arrive split
  across OpenAI-compatible stream chunks (name in chunk 0, arguments
  spread over chunks 1..N).
* StreamingEditor rate-limited edit flush + overflow chunking +
  progress header swap.

These are pure mocks — no network, no LLM, no aiogram bot. The agent
loop is exercised by stubbing ``client.chat.completions.create`` to
return either a streamed async iterator (streaming branch) or a
non-streamed ``resp`` (classic branch).
"""

from __future__ import annotations

import types
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from kycai.telegram.streaming import StreamingEditor


# ── helpers ───────────────────────────────────────────────────────────────


def _mk_stream_chunks(chunks: list[Any]):
    """Build an async iterator from pre-assembled chunk objects."""

    async def gen():
        for c in chunks:
            yield c

    return gen()


def _delta(content: str | None = None, tool_calls: list[Any] | None = None):
    return SimpleNamespace(content=content, tool_calls=tool_calls)


def _chunk(delta_obj):
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta_obj)])


def _tc_delta(index: int, *, id_: str | None = None, name: str | None = None,
              arguments: str | None = None):
    fn = SimpleNamespace(name=name, arguments=arguments)
    return SimpleNamespace(index=index, id=id_, function=fn)


# ── StreamingEditor UX ────────────────────────────────────────────────────


class _FakeSentMessage:
    def __init__(self) -> None:
        self.edits: list[str] = []

    async def edit_text(self, text: str, **kwargs: Any) -> None:
        self.edits.append(text)


class _FakeBot:
    async def send_chat_action(self, *a: Any, **kw: Any) -> None:
        pass


class _FakeMessage:
    def __init__(self) -> None:
        self.sent: list[_FakeSentMessage] = []
        self.chat = SimpleNamespace(id=1)
        self.bot = _FakeBot()

    async def answer(self, text: str, **kwargs: Any) -> _FakeSentMessage:
        sent = _FakeSentMessage()
        sent.edits.append(text)  # initial send counts as an "edit" for assertions
        self.sent.append(sent)
        return sent


@pytest.mark.asyncio
async def test_streaming_editor_progress_swap_and_deltas():
    msg = _FakeMessage()
    editor = StreamingEditor(msg, edit_interval=0.0)  # force flush on every delta
    await editor.start()
    # First progress phase before any content — header renders alone.
    await editor.on_progress("searching")
    await editor.on_delta("Привет, ")
    await editor.on_delta("это стриминг")
    await editor.on_progress("synthesizing")
    await editor.on_delta(" от модели.")
    await editor.finalize(editor.full_text)

    assert len(msg.sent) == 1  # single message edited in place
    history = msg.sent[0].edits
    assert history[0] == "⏳ Генерирую..." or history[0] in {
        "🧠 Анализирую…",
        "🔍 Ищу в интернете…",
    }
    # Final text must be visible in the last edit.
    assert "Привет, это стриминг от модели." in history[-1]


@pytest.mark.asyncio
async def test_streaming_editor_chunks_overflow():
    msg = _FakeMessage()
    editor = StreamingEditor(msg, edit_interval=0.0, chunk_limit=50)
    await editor.start()
    await editor.on_delta("a" * 30)
    await editor.on_delta("b" * 30)  # triggers overflow → new message
    await editor.finalize()
    assert len(msg.sent) == 2
    # First message keeps only the first 30 a's (sent before the overflow).
    assert msg.sent[0].edits[-1].endswith("a" * 30)
    # Second message begins with the overflow chunk.
    assert msg.sent[1].edits[-1].startswith("b" * 30) or "b" in msg.sent[1].edits[-1]


# ── agent_loop delta accumulation ─────────────────────────────────────────


@pytest.mark.asyncio
async def test_agent_loop_streaming_accumulates_tool_call_delta_fragments(
    monkeypatch,
):
    """Streaming: tool_call delta fragments (name in one chunk, args across
    several) must be reassembled; then the loop executes the tool and, on
    the next iteration, the final content is streamed via delta_cb."""
    from kycai.agents import agent_loop

    # Iteration 1 — streamed tool_call split over 4 chunks + a no-content delta.
    it1 = _mk_stream_chunks([
        _chunk(_delta(tool_calls=[_tc_delta(0, id_="call_1", name="web_search")])),
        _chunk(_delta(tool_calls=[_tc_delta(0, arguments='{"qu')])),
        _chunk(_delta(tool_calls=[_tc_delta(0, arguments='ery":"x"')])),
        _chunk(_delta(tool_calls=[_tc_delta(0, arguments='}')])),
    ])
    # Iteration 2 — pure content deltas (final synthesis).
    it2 = _mk_stream_chunks([
        _chunk(_delta(content="The ")),
        _chunk(_delta(content="answer ")),
        _chunk(_delta(content="is x.")),
    ])
    call_sequence = iter([it1, it2])

    class _FakeClient:
        class chat:
            class completions:
                @staticmethod
                async def create(**kwargs):
                    assert kwargs.get("stream") is True
                    return next(call_sequence)

    # Stub _resolve_client and tool executor.
    monkeypatch.setattr(
        agent_loop, "_resolve_client", lambda _ak: (_FakeClient, False)
    )

    async def fake_search(args, *, user_id, redis, **_kwargs):
        return {"results": [{"title": "t", "url": "https://example.com/a"}]}

    monkeypatch.setattr(
        agent_loop, "TOOL_EXECUTORS",
        {"web_search": fake_search, "web_fetch": fake_search,
         "weather_fetch": fake_search}
    )

    deltas: list[str] = []
    phases: list[str] = []

    async def delta_cb(t: str) -> None:
        deltas.append(t)

    async def progress_cb(p: str) -> None:
        phases.append(p)

    result = await agent_loop.handle_tooled_conversation(
        "test-user",
        "test",
        role="reasoning",
        redis=MagicMock(),
        progress_cb=progress_cb,
        delta_cb=delta_cb,
    )

    # Final content must be what the second-iteration stream produced.
    assert "The answer is x." in result
    # Deltas from BOTH iterations flow through (iter1 had no content
    # deltas, iter2 had three).
    assert "".join(deltas) == "The answer is x."
    # Tool-phase marker must have fired.
    assert "searching" in phases
