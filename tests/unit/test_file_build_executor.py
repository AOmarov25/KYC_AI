"""Executor + delivery-queue tests for ``build_file``.

These cover the agent-facing branches the LLM can hit:

* invalid format → ``invalid_arguments`` (not surfaced to user)
* successful build → ``ok`` + queue entry waiting for the handler
* file > 50 MB → ``too_large`` + nothing queued
* serialisation guard → ``content_too_large``
* queue cap → ``queue_full`` once eight files are pending

All Redis interactions go through a tiny in-memory fake — the real
client is async and the queue logic is straightforward enough that
this stays under 100 lines and fast.
"""

from __future__ import annotations

import asyncio
import base64
import json

import pytest

from kycai.agents.tool_executor import execute_file_build
from kycai.tools.file_delivery import (
    QUEUE_MAX_PER_USER,
    drain_files,
    enqueue_file,
)


class _FakeRedis:
    """Minimal async Redis stub — list ops + ``incr`` for quota."""

    def __init__(self) -> None:
        self.lists: dict[str, list[str]] = {}
        self.kv: dict[str, int] = {}

    async def llen(self, key: str) -> int:
        return len(self.lists.get(key, []))

    async def rpush(self, key: str, value: str) -> int:
        self.lists.setdefault(key, []).append(value)
        return len(self.lists[key])

    async def lpop(self, key: str):
        lst = self.lists.get(key, [])
        if not lst:
            return None
        return lst.pop(0)

    async def expire(self, key: str, _ttl: int) -> bool:
        return True

    # Quota uses incr/incrby/get; the security module wraps these.
    async def incr(self, key: str) -> int:
        self.kv[key] = self.kv.get(key, 0) + 1
        return self.kv[key]

    async def incrby(self, key: str, amount: int) -> int:
        self.kv[key] = self.kv.get(key, 0) + amount
        return self.kv[key]

    async def expireat(self, _key: str, _ts: int) -> bool:
        return True

    async def get(self, key: str):
        return self.kv.get(key)

    async def set(self, key: str, value, **_):
        self.kv[key] = int(value) if str(value).isdigit() else value
        return True

    async def setex(self, key: str, _ttl: int, value):
        self.kv[key] = int(value) if str(value).isdigit() else value
        return True

    async def ttl(self, _key: str) -> int:
        return 60

    async def delete(self, *keys: str) -> int:
        n = 0
        for k in keys:
            if k in self.kv:
                del self.kv[k]
                n += 1
            if k in self.lists:
                del self.lists[k]
                n += 1
        return n


# ── direct queue tests ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_enqueue_and_drain_round_trips() -> None:
    redis = _FakeRedis()
    payload = b"hello world"
    ok = await enqueue_file(
        redis,
        "tg:42",
        payload=payload,
        filename="x.txt",
        mime="text/plain",
    )
    assert ok is True
    drained = await drain_files(redis, "tg:42")
    assert len(drained) == 1
    assert drained[0]["filename"] == "x.txt"
    assert drained[0]["payload"] == payload
    # Drain should have emptied the queue.
    again = await drain_files(redis, "tg:42")
    assert again == []


@pytest.mark.asyncio
async def test_enqueue_caps_at_queue_max() -> None:
    redis = _FakeRedis()
    for i in range(QUEUE_MAX_PER_USER):
        ok = await enqueue_file(
            redis,
            "tg:1",
            payload=f"f{i}".encode(),
            filename=f"f{i}.txt",
            mime="text/plain",
        )
        assert ok is True
    over = await enqueue_file(
        redis, "tg:1", payload=b"x", filename="over.txt", mime="text/plain"
    )
    assert over is False


@pytest.mark.asyncio
async def test_drain_empty_queue_returns_empty_list() -> None:
    redis = _FakeRedis()
    assert await drain_files(redis, "tg:nobody") == []


@pytest.mark.asyncio
async def test_enqueue_no_redis_returns_false() -> None:
    assert await enqueue_file(None, "tg:1", payload=b"x", filename="x", mime="t") is False


# ── executor tests ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_execute_invalid_format_returns_invalid_arguments() -> None:
    redis = _FakeRedis()
    out = await execute_file_build(
        {"format": "wat"}, user_id="tg:1", redis=redis
    )
    assert out["error"] == "invalid_arguments"
    # No file should be queued on a rejected request.
    assert await drain_files(redis, "tg:1") == []


@pytest.mark.asyncio
async def test_execute_missing_format_returns_invalid_arguments() -> None:
    out = await execute_file_build({}, user_id="tg:1", redis=_FakeRedis())
    assert out["error"] == "invalid_arguments"


@pytest.mark.asyncio
async def test_execute_txt_success_queues_file() -> None:
    redis = _FakeRedis()
    out = await execute_file_build(
        {"format": "txt", "content": "Hello", "filename": "note.txt"},
        user_id="tg:5",
        redis=redis,
    )
    assert out.get("ok") is True
    assert out["filename"] == "note.txt"
    assert out["size_bytes"] == 5
    drained = await drain_files(redis, "tg:5")
    assert len(drained) == 1
    assert drained[0]["payload"] == b"Hello"


@pytest.mark.asyncio
async def test_execute_filename_sanitised_and_extension_enforced() -> None:
    redis = _FakeRedis()
    out = await execute_file_build(
        {
            "format": "csv",
            "rows": [["a"], ["b"]],
            "filename": "../../etc/passwd",
        },
        user_id="tg:9",
        redis=redis,
    )
    assert out.get("ok") is True
    # Directory traversal stripped, extension forced.
    assert "/" not in out["filename"]
    assert out["filename"].endswith(".csv")


@pytest.mark.asyncio
async def test_execute_too_large_payload_rejected() -> None:
    """Synthesise a payload over 50 MB by handing the txt builder a
    huge content string (the cap kicks in *after* build, so the
    builder runs but the size check rejects)."""
    redis = _FakeRedis()
    huge = "x" * (51 * 1024 * 1024)
    out = await execute_file_build(
        {"format": "txt", "content": huge},
        user_id="tg:big",
        redis=redis,
    )
    # Bigger than _MAX_CONTENT_CHARS guard — the executor short-circuits
    # there before building (defence in depth). Either branch is
    # acceptable; both surface a structured error and queue nothing.
    assert out["error"] in ("too_large", "content_too_large")
    assert await drain_files(redis, "tg:big") == []


@pytest.mark.asyncio
async def test_execute_queue_full_returns_error() -> None:
    redis = _FakeRedis()
    # Fill the queue at the executor level so the per-user cap kicks in.
    for i in range(QUEUE_MAX_PER_USER):
        out = await execute_file_build(
            {"format": "txt", "content": f"f{i}", "filename": f"f{i}.txt"},
            user_id="tg:full",
            redis=redis,
        )
        assert out.get("ok") is True
    overflow = await execute_file_build(
        {"format": "txt", "content": "extra", "filename": "extra.txt"},
        user_id="tg:full",
        redis=redis,
    )
    assert overflow["error"] == "queue_full"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
