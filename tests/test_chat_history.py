"""Tests for Redis-backed conversation history."""

from __future__ import annotations

import pytest

from kycai.chat.history import append_message, clear_history, load_history, trim_history
from tests.fake_redis import FakeRedis


@pytest.fixture()
def redis():
    return FakeRedis()


async def test_empty_history(redis):
    assert await load_history(redis, 111) == []


async def test_append_and_load(redis):
    await append_message(redis, 111, "user", "hello")
    await append_message(redis, 111, "assistant", "hi")
    msgs = await load_history(redis, 111)
    assert len(msgs) == 2
    assert msgs[0] == {"role": "user", "content": "hello"}


async def test_clear(redis):
    await append_message(redis, 222, "user", "x")
    await clear_history(redis, 222)
    assert await load_history(redis, 222) == []


async def test_trim(redis):
    for i in range(25):
        await append_message(redis, 333, "user", f"m{i}")
    await trim_history(redis, 333, max_messages=10)
    msgs = await load_history(redis, 333)
    assert len(msgs) == 10
    assert msgs[-1]["content"] == "m24"


async def test_isolation(redis):
    await append_message(redis, 1, "user", "a")
    await append_message(redis, 2, "user", "b")
    assert len(await load_history(redis, 1)) == 1
    assert len(await load_history(redis, 2)) == 1
