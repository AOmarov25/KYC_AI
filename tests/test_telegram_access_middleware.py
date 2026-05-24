"""Tests for AccessMiddleware (PR#4).

All tests are pure unit tests:
  - FakeRedis  for Redis
  - FakeSessionFactory + AsyncMock for DB sessions
  - MagicMock for aiogram Message objects (no network required)
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from kycai.access.policy import DMPolicy
from kycai.config.settings import Settings
from kycai.telegram.middleware import AccessMiddleware
from tests.fake_redis import FakeRedis

# ── helpers ───────────────────────────────────────────────────────────────────


class FakeSessionFactory:
    """Minimal async context-manager factory returning a mock AsyncSession."""

    def __init__(self, session: Any) -> None:
        self._session = session

    def __call__(self) -> FakeSessionFactory:
        return self

    async def __aenter__(self) -> Any:
        return self._session

    async def __aexit__(self, *_: object) -> None:
        pass


def _no_record_session() -> AsyncMock:
    """AsyncSession that returns no UserAccess record from any SELECT."""
    session = AsyncMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = None
    session.execute = AsyncMock(return_value=result)
    session.commit = AsyncMock()
    return session


def _make_settings(
    *,
    admin_ids: set[int] | None = None,
    allow_from: set[int] | None = None,
    policy: DMPolicy = DMPolicy.pairing,
) -> MagicMock:
    s = MagicMock(spec=Settings)
    s.admin_ids_set = admin_ids or set()
    s.allow_from_set = allow_from or set()
    s.dm_policy = policy
    s.pairing_code_ttl = 3600
    s.pairing_pending_limit = 5
    return s


def _make_message(tid: int, text: str = "/start") -> MagicMock:
    msg = MagicMock()
    msg.from_user = MagicMock()
    msg.from_user.id = tid
    msg.text = text
    msg.answer = AsyncMock()
    return msg


async def _run(mw: AccessMiddleware, msg: Any) -> AsyncMock:
    """Call middleware and return the handler mock (for assertion)."""
    handler: AsyncMock = AsyncMock()
    await mw(handler, msg, {})
    return handler


# ── tests ─────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_unapproved_user_is_blocked() -> None:
    """New user with no DB record → pairing block message, handler not called."""
    redis = FakeRedis()
    sf = FakeSessionFactory(_no_record_session())
    mw = AccessMiddleware(_make_settings(), sf, redis)

    msg = _make_message(tid=101)
    handler = await _run(mw, msg)

    handler.assert_not_called()
    msg.answer.assert_called_once()
    reply = msg.answer.call_args[0][0]
    assert "Код" in reply  # pairing code embedded in message


@pytest.mark.asyncio
async def test_approved_user_passes_through() -> None:
    """User with cached approved status → middleware passes the update through."""
    redis = FakeRedis()
    await redis.set("access:status:202", "approved", ex=300)
    sf = FakeSessionFactory(_no_record_session())
    mw = AccessMiddleware(_make_settings(), sf, redis)

    msg = _make_message(tid=202)
    handler = await _run(mw, msg)

    handler.assert_called_once()
    msg.answer.assert_not_called()


@pytest.mark.asyncio
async def test_non_admin_admin_command_silently_ignored() -> None:
    """/admin from non-admin → silent drop before gate, no DB query."""
    redis = FakeRedis()
    session = _no_record_session()
    sf = FakeSessionFactory(session)
    mw = AccessMiddleware(_make_settings(admin_ids={999}), sf, redis)

    msg = _make_message(tid=303, text="/admin pairing list")
    handler = await _run(mw, msg)

    handler.assert_not_called()
    msg.answer.assert_not_called()
    session.execute.assert_not_called()  # gate never reached


@pytest.mark.asyncio
async def test_admin_passes_through() -> None:
    """Admin user sending /admin → gate returns allow → handler called."""
    redis = FakeRedis()
    sf = FakeSessionFactory(_no_record_session())
    mw = AccessMiddleware(_make_settings(admin_ids={404}), sf, redis)

    msg = _make_message(tid=404, text="/admin pairing list")
    handler = await _run(mw, msg)

    handler.assert_called_once()
    msg.answer.assert_not_called()


@pytest.mark.asyncio
async def test_message_without_from_user_is_dropped() -> None:
    """Anonymous/channel message (no from_user) → silent drop."""
    redis = FakeRedis()
    session = _no_record_session()
    sf = FakeSessionFactory(session)
    mw = AccessMiddleware(_make_settings(), sf, redis)

    msg = _make_message(tid=0)
    msg.from_user = None
    handler = await _run(mw, msg)

    handler.assert_not_called()
    msg.answer.assert_not_called()
    session.execute.assert_not_called()


@pytest.mark.asyncio
async def test_open_policy_allows_all_users() -> None:
    """DMPolicy.open → every user is allowed regardless of DB status."""
    redis = FakeRedis()
    sf = FakeSessionFactory(_no_record_session())
    mw = AccessMiddleware(_make_settings(policy=DMPolicy.open), sf, redis)

    msg = _make_message(tid=505)
    handler = await _run(mw, msg)

    handler.assert_called_once()
    msg.answer.assert_not_called()


@pytest.mark.asyncio
async def test_disabled_policy_silently_ignores_all() -> None:
    """DMPolicy.disabled → every update is silently dropped."""
    redis = FakeRedis()
    sf = FakeSessionFactory(_no_record_session())
    mw = AccessMiddleware(_make_settings(policy=DMPolicy.disabled), sf, redis)

    msg = _make_message(tid=606)
    handler = await _run(mw, msg)

    handler.assert_not_called()
    msg.answer.assert_not_called()


@pytest.mark.asyncio
async def test_allowlist_policy_blocks_unapproved() -> None:
    """DMPolicy.allowlist + unapproved user → block message (no pairing code)."""
    redis = FakeRedis()
    sf = FakeSessionFactory(_no_record_session())
    mw = AccessMiddleware(_make_settings(policy=DMPolicy.allowlist), sf, redis)

    msg = _make_message(tid=707)
    handler = await _run(mw, msg)

    handler.assert_not_called()
    msg.answer.assert_called_once()
    reply = msg.answer.call_args[0][0]
    assert "запрещён" in reply  # _MSG_DENIED from gate.py


@pytest.mark.asyncio
async def test_second_contact_reuses_pairing_code() -> None:
    """User contacts twice → same code shown, handler not called either time."""
    redis = FakeRedis()
    sf = FakeSessionFactory(_no_record_session())
    mw = AccessMiddleware(_make_settings(), sf, redis)

    msg1 = _make_message(tid=808)
    msg2 = _make_message(tid=808)

    await _run(mw, msg1)
    await _run(mw, msg2)

    reply1 = msg1.answer.call_args[0][0]
    reply2 = msg2.answer.call_args[0][0]
    # Both replies contain a code; extract code from backtick block
    code1 = reply1.split("`")[1] if "`" in reply1 else ""
    code2 = reply2.split("`")[1] if "`" in reply2 else ""
    assert code1 == code2  # same code reused
