"""Tests for the per-tier sandbox quota counters."""

from __future__ import annotations

import asyncio

import pytest

from kycai.sandbox.quota import allow_and_bump, peek


class StubRedis:
    def __init__(self):
        self.store: dict[str, str] = {}

    async def get(self, k):
        return self.store.get(k)

    async def incr(self, k):
        cur = int(self.store.get(k, "0"))
        self.store[k] = str(cur + 1)
        return cur + 1

    async def decr(self, k):
        cur = int(self.store.get(k, "0"))
        self.store[k] = str(cur - 1)
        return cur - 1

    async def expire(self, k, ttl):
        return True


def test_free_tier_zero_cap():
    async def _run():
        return await allow_and_bump(StubRedis(), 1, "free")

    allowed, new, cap = asyncio.run(_run())
    assert allowed is False
    assert cap == 0


def test_admin_uncapped_still_counts():
    async def _run():
        r = StubRedis()
        for _ in range(3):
            await allow_and_bump(r, 2, "admin")
        return await peek(r, 2)

    assert asyncio.run(_run()) == 3


def test_pro_blocks_at_101():
    async def _run():
        r = StubRedis()
        # 100 allowed → 101st blocked
        for i in range(100):
            allowed, *_ = await allow_and_bump(r, 3, "pro")
            assert allowed, f"stopped early at {i}"
        allowed, new, cap = await allow_and_bump(r, 3, "pro")
        return allowed, new, cap

    allowed, new, cap = asyncio.run(_run())
    assert allowed is False
    assert new == 100  # rolled back
    assert cap == 100
