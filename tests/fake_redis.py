"""Minimal async Redis stub for unit tests.

Implements only the commands used by kycai.access:
  get, set (with ex/nx), delete, incr, decr, expire, ttl, ping,
  scan_iter (async generator), pipeline() context manager.

Not suitable for integration tests — use a real Redis or fakeredis there.
"""

from __future__ import annotations

import fnmatch
import time
from typing import Any


class FakeRedis:
    """In-memory async Redis replacement."""

    def __init__(self) -> None:
        self._data: dict[str, str] = {}
        self._expiry: dict[str, float] = {}
        # Sorted sets: key -> {member: score}
        self._zsets: dict[str, dict[str, float]] = {}

    # ── expiry bookkeeping ────────────────────────────────────────────────────

    def _is_expired(self, key: str) -> bool:
        exp = self._expiry.get(key)
        return exp is not None and time.monotonic() > exp

    def _clean(self, key: str) -> None:
        """Evict key if expired."""
        if self._is_expired(key):
            self._data.pop(key, None)
            self._zsets.pop(key, None)
            self._expiry.pop(key, None)

    # ── commands ──────────────────────────────────────────────────────────────

    async def get(self, key: str) -> str | None:
        self._clean(key)
        return self._data.get(key)

    async def set(
        self,
        key: str,
        value: Any,
        ex: int | None = None,
        nx: bool = False,
    ) -> bool | None:
        self._clean(key)
        if nx and key in self._data:
            return None  # key exists → NX failed
        self._data[key] = str(value)
        if ex is not None:
            self._expiry[key] = time.monotonic() + ex
        else:
            self._expiry.pop(key, None)
        return True

    async def delete(self, *keys: str) -> int:
        count = 0
        for k in keys:
            if k in self._data or k in self._zsets:
                self._data.pop(k, None)
                self._zsets.pop(k, None)
                self._expiry.pop(k, None)
                count += 1
        return count

    async def incr(self, key: str) -> int:
        self._clean(key)
        val = int(self._data.get(key, "0")) + 1
        self._data[key] = str(val)
        return val

    async def incrby(self, key: str, amount: int) -> int:
        self._clean(key)
        val = int(self._data.get(key, "0")) + amount
        self._data[key] = str(val)
        return val

    async def decr(self, key: str) -> int:
        self._clean(key)
        val = int(self._data.get(key, "0")) - 1
        self._data[key] = str(val)
        return val

    async def expire(self, key: str, seconds: int) -> int:
        if (key in self._data or key in self._zsets) and not self._is_expired(key):
            self._expiry[key] = time.monotonic() + seconds
            return 1
        return 0

    async def ttl(self, key: str) -> int:
        self._clean(key)
        if key not in self._data and key not in self._zsets:
            return -2
        exp = self._expiry.get(key)
        if exp is None:
            return -1
        return max(0, int(exp - time.monotonic()))

    # ── sorted-set commands (Phase 11A burst guard) ──────────────────────────

    async def zadd(self, key: str, mapping: dict[str, float]) -> int:
        self._clean(key)
        store = self._zsets.setdefault(key, {})
        added = 0
        for member, score in mapping.items():
            if member not in store:
                added += 1
            store[member] = float(score)
        return added

    async def zremrangebyscore(self, key: str, min_: float, max_: float) -> int:
        self._clean(key)
        store = self._zsets.get(key)
        if not store:
            return 0
        to_remove = [m for m, s in store.items() if min_ <= s <= max_]
        for m in to_remove:
            store.pop(m, None)
        return len(to_remove)

    async def zcard(self, key: str) -> int:
        self._clean(key)
        return len(self._zsets.get(key, {}))

    async def ping(self) -> bool:
        return True

    async def aclose(self) -> None:
        pass

    async def scan_iter(self, pattern: str):
        """Async generator yielding keys matching *pattern* (glob syntax)."""
        for key in list(self._data.keys()):
            if not self._is_expired(key) and fnmatch.fnmatch(key, pattern):
                yield key

    def pipeline(self, transaction: bool = False) -> _FakePipeline:
        return _FakePipeline(self)


class _FakePipeline:
    """Buffered pipeline that executes commands sequentially on flush."""

    def __init__(self, redis: FakeRedis) -> None:
        self._redis = redis
        self._cmds: list[tuple] = []

    # ── async context manager ─────────────────────────────────────────────────

    async def __aenter__(self) -> _FakePipeline:
        return self

    async def __aexit__(self, *_: object) -> None:
        pass

    # ── queued commands (sync, return self for chaining) ─────────────────────

    def set(
        self,
        key: str,
        value: Any,
        ex: int | None = None,
        nx: bool = False,
    ) -> _FakePipeline:
        self._cmds.append(("set", key, value, ex, nx))
        return self

    def delete(self, *keys: str) -> _FakePipeline:
        self._cmds.append(("delete", keys))
        return self

    def incrby(self, key: str, amount: int) -> _FakePipeline:
        self._cmds.append(("incrby", key, amount))
        return self

    def incr(self, key: str) -> _FakePipeline:
        self._cmds.append(("incr", key))
        return self

    def decr(self, key: str) -> _FakePipeline:
        self._cmds.append(("decr", key))
        return self

    def expire(self, key: str, seconds: int) -> _FakePipeline:
        self._cmds.append(("expire", key, seconds))
        return self

    def zadd(self, key: str, mapping: dict[str, float]) -> _FakePipeline:
        self._cmds.append(("zadd", key, mapping))
        return self

    def zremrangebyscore(self, key: str, min_: float, max_: float) -> _FakePipeline:
        self._cmds.append(("zremrangebyscore", key, min_, max_))
        return self

    def zcard(self, key: str) -> _FakePipeline:
        self._cmds.append(("zcard", key))
        return self

    # ── execution ─────────────────────────────────────────────────────────────

    async def execute(self) -> list[Any]:
        results: list[Any] = []
        for cmd in self._cmds:
            op = cmd[0]
            if op == "set":
                _, key, value, ex, nx = cmd
                results.append(await self._redis.set(key, value, ex=ex, nx=nx))
            elif op == "delete":
                _, keys = cmd
                results.append(await self._redis.delete(*keys))
            elif op == "incrby":
                results.append(await self._redis.incrby(cmd[1], cmd[2]))
            elif op == "incr":
                results.append(await self._redis.incr(cmd[1]))
            elif op == "decr":
                results.append(await self._redis.decr(cmd[1]))
            elif op == "expire":
                results.append(await self._redis.expire(cmd[1], cmd[2]))
            elif op == "zadd":
                results.append(await self._redis.zadd(cmd[1], cmd[2]))
            elif op == "zremrangebyscore":
                results.append(await self._redis.zremrangebyscore(cmd[1], cmd[2], cmd[3]))
            elif op == "zcard":
                results.append(await self._redis.zcard(cmd[1]))
        self._cmds.clear()
        return results

    async def reset(self) -> None:
        self._cmds.clear()
