from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from kycai.rate_limit.limiter import RateLimitError
from kycai.telegram.middleware import RateLimitMiddleware


class _SessionFactory:
    def __call__(self):
        return self

    async def __aenter__(self):
        return object()

    async def __aexit__(self, *_):
        return None


@pytest.mark.asyncio
async def test_rate_limit_backend_error_degrades_and_allows(monkeypatch) -> None:
    middleware = RateLimitMiddleware(_SessionFactory(), redis=object())

    async def _plan(*_args, **_kwargs):
        return "free"

    calls = {"n": 0}

    async def _check_request(*_args, **_kwargs):
        calls["n"] += 1
        raise RuntimeError("redis down")

    async def _check_daily(*_args, **_kwargs):
        return None

    monkeypatch.setattr("kycai.db.queries.get_user_plan", _plan)
    monkeypatch.setattr("kycai.telegram.middleware.check_request_limit", _check_request)
    monkeypatch.setattr("kycai.telegram.middleware.check_daily_limit", _check_daily)

    msg = AsyncMock()
    msg.from_user = SimpleNamespace(id=42)
    msg.text = "hello"
    msg.answer = AsyncMock()

    handler = AsyncMock(return_value="ok")
    data: dict[str, object] = {}

    result = await middleware(handler, msg, data)

    assert result == "ok"
    assert calls["n"] == 2  # one retry
    assert data["plan"] == "free"
    assert data["rate_limit_degraded"] is True
    msg.answer.assert_not_awaited()


@pytest.mark.asyncio
async def test_rate_limit_error_blocks_handler(monkeypatch) -> None:
    middleware = RateLimitMiddleware(_SessionFactory(), redis=object())

    async def _plan(*_args, **_kwargs):
        return "free"

    async def _check_request(*_args, **_kwargs):
        raise RateLimitError("too many requests")

    async def _check_daily(*_args, **_kwargs):
        return None

    monkeypatch.setattr("kycai.db.queries.get_user_plan", _plan)
    monkeypatch.setattr("kycai.telegram.middleware.check_request_limit", _check_request)
    monkeypatch.setattr("kycai.telegram.middleware.check_daily_limit", _check_daily)

    msg = AsyncMock()
    msg.from_user = SimpleNamespace(id=42)
    msg.text = "hello"
    msg.answer = AsyncMock()

    handler = AsyncMock(return_value="ok")
    data: dict[str, object] = {}

    result = await middleware(handler, msg, data)

    assert result is None
    msg.answer.assert_awaited_once_with("too many requests")
    handler.assert_not_awaited()
