"""Reply-cache: cache + lookup of assistant message bodies by
Telegram message_id, used by the reply-to-document repackage flow."""

from __future__ import annotations

import pytest

from kycai.telegram.reply_cache import (
    cache_assistant_message,
    get_assistant_message,
)
from tests.fake_redis import FakeRedis


TID = 7777777
MSG_ID = 12345


@pytest.fixture
def redis() -> FakeRedis:
    return FakeRedis()


async def test_cache_then_get(redis):
    await cache_assistant_message(redis, TID, MSG_ID, "hello world")
    body = await get_assistant_message(redis, TID, MSG_ID)
    assert body == "hello world"


async def test_get_miss_returns_none(redis):
    assert await get_assistant_message(redis, TID, 999) is None


async def test_cache_no_redis_is_noop(redis):
    # Passing None must not raise.
    await cache_assistant_message(None, TID, MSG_ID, "x")
    assert await get_assistant_message(None, TID, MSG_ID) is None


async def test_cache_empty_body_skipped(redis):
    await cache_assistant_message(redis, TID, MSG_ID, "")
    assert await get_assistant_message(redis, TID, MSG_ID) is None


async def test_cache_caps_at_200kb(redis):
    big = "a" * (250 * 1024)
    await cache_assistant_message(redis, TID, MSG_ID, big)
    body = await get_assistant_message(redis, TID, MSG_ID)
    assert body is not None
    assert len(body) == 200 * 1024


async def test_distinct_users_isolated(redis):
    await cache_assistant_message(redis, 1, MSG_ID, "one")
    await cache_assistant_message(redis, 2, MSG_ID, "two")
    assert await get_assistant_message(redis, 1, MSG_ID) == "one"
    assert await get_assistant_message(redis, 2, MSG_ID) == "two"
