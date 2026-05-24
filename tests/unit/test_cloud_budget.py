"""Unit tests for the pre-call cloud budget gate (Stage 5.0 pre-check).

Covers:
- Shape: daily_cap=0 returns (allowed=False, daily_cap_zero) regardless
  of everything else.
- No tg_id: cannot identify user → block.
- No factory available: fail-closed with db_unavailable.
- User not onboarded: unknown_user reason.
- First-ever cloud call (no row): allowed with full daily cap remaining.
- Day rolled over: used_today treated as 0 (lazy reset).
- Month rolled over: used_month treated as 0.
- Daily cap hit: blocked with daily_cap_exceeded.
- Monthly cap hit: blocked with monthly_cap_exceeded (takes priority
  over daily — even if today's budget looks fresh).
- DB query raises: fail-closed with db_unavailable, no exception leaks.
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from unittest.mock import MagicMock

import pytest

from kycai.llm import cloud_budget as cb


# ── fake session infrastructure ────────────────────────────────────────────


class _Row:
    """Duck-typed SQLAlchemy Row — accesses by attribute name match the
    SELECT column list in check_budget's query."""

    def __init__(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)


class _FakeSession:
    """Queues a list of "what the next execute() should return".

    Each entry is either:
      - a uuid.UUID (scalar, simulates the users.id lookup)
      - None (scalar None — user not onboarded)
      - a _Row instance (returned by .first())
      - Exception class (raised)
    """

    def __init__(self, responses: list[Any]):
        self._responses = list(responses)
        self.committed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self, stmt, params=None):
        if not self._responses:
            raise AssertionError("FakeSession: ran out of queued responses")
        r = self._responses.pop(0)
        if isinstance(r, type) and issubclass(r, Exception):
            raise r("simulated db failure")
        # Build a result that exposes .scalar_one_or_none() (for the
        # User.id select) and .first() (for the user_cloud_budget select).
        result = MagicMock()
        if isinstance(r, _Row):
            result.first.return_value = r
            result.scalar_one_or_none.return_value = uuid.uuid4()  # won't read
        elif r is None:
            result.first.return_value = None
            result.scalar_one_or_none.return_value = None
        elif isinstance(r, uuid.UUID):
            result.scalar_one_or_none.return_value = r
            result.first.return_value = None  # if caller reads
        else:
            raise AssertionError(f"unhandled queued response: {r!r}")
        return result


def _factory_returning(*responses):
    session = _FakeSession(list(responses))

    def _make():
        return session

    return _make, session


@pytest.fixture(autouse=True)
def _reset_factory_globals(monkeypatch):
    """Each test starts with a fresh globals state."""
    monkeypatch.setattr(cb, "_SESSION_FACTORY", None)
    monkeypatch.setattr(cb, "_LAZY_FACTORY", None)
    yield
    monkeypatch.setattr(cb, "_SESSION_FACTORY", None)
    monkeypatch.setattr(cb, "_LAZY_FACTORY", None)


# ── shape / short-circuits ─────────────────────────────────────────────────


class TestShortCircuits:
    async def test_daily_cap_zero_blocks_without_db(self):
        """Plan with no cloud allowance never reaches DB."""
        decision = await cb.check_budget(
            caller_tid=12345, daily_cap_usd=0.0, monthly_cap_usd=0.0
        )
        assert decision.allowed is False
        assert decision.reason == "daily_cap_zero"
        assert decision.remaining_usd == 0.0

    async def test_no_tg_id_blocks(self):
        decision = await cb.check_budget(
            caller_tid=None, daily_cap_usd=1.0, monthly_cap_usd=10.0
        )
        assert decision.allowed is False
        assert decision.reason == "no_tg_id"

    async def test_no_factory_available_fails_closed(self, monkeypatch):
        """No session_factory registered + lazy build fails → block."""
        # Lazy build will attempt to import kycai.db.session; patch to
        # force the "no engine available" path.
        def _broken_get_factory():
            return None

        monkeypatch.setattr(cb, "_get_factory", _broken_get_factory)

        decision = await cb.check_budget(
            caller_tid=42, daily_cap_usd=1.0, monthly_cap_usd=10.0
        )
        assert decision.allowed is False
        assert decision.reason == "db_unavailable"


# ── user resolution ────────────────────────────────────────────────────────


class TestUserResolution:
    async def test_unknown_user_blocks(self):
        factory, _ = _factory_returning(None)  # scalar_one_or_none returns None
        cb.set_session_factory(factory)

        decision = await cb.check_budget(
            caller_tid=42, daily_cap_usd=1.0, monthly_cap_usd=10.0
        )
        assert decision.allowed is False
        assert decision.reason == "unknown_user"


# ── happy paths ────────────────────────────────────────────────────────────


class TestHappyPath:
    async def test_first_call_no_row_gets_full_cap(self):
        user_uuid = uuid.uuid4()
        # Sequence: SELECT User.id → user_uuid; SELECT user_cloud_budget → None
        factory, _ = _factory_returning(user_uuid, None)
        cb.set_session_factory(factory)

        decision = await cb.check_budget(
            caller_tid=42, daily_cap_usd=0.20, monthly_cap_usd=2.00
        )
        assert decision.allowed is True
        assert decision.reason == "ok"
        assert decision.remaining_usd == pytest.approx(0.20)

    async def test_partial_daily_spend_allows_with_remaining(self):
        user_uuid = uuid.uuid4()
        row = _Row(
            used_today_usd=Decimal("0.05"),
            used_month_usd=Decimal("0.50"),
            reset_day=date.today(),
            day_rolled=False,
            month_rolled=False,
        )
        factory, _ = _factory_returning(user_uuid, row)
        cb.set_session_factory(factory)

        decision = await cb.check_budget(
            caller_tid=42, daily_cap_usd=0.20, monthly_cap_usd=2.00
        )
        assert decision.allowed is True
        assert decision.reason == "ok"
        assert decision.remaining_usd == pytest.approx(0.15)

    async def test_day_rolled_resets_used_today(self):
        """Stored reset_day < today → treat used_today as 0."""
        user_uuid = uuid.uuid4()
        row = _Row(
            used_today_usd=Decimal("0.20"),  # yesterday's full spend
            used_month_usd=Decimal("0.50"),
            reset_day=date.today() - timedelta(days=1),
            day_rolled=True,  # Postgres-computed flag
            month_rolled=False,
        )
        factory, _ = _factory_returning(user_uuid, row)
        cb.set_session_factory(factory)

        decision = await cb.check_budget(
            caller_tid=42, daily_cap_usd=0.20, monthly_cap_usd=2.00
        )
        assert decision.allowed is True
        assert decision.remaining_usd == pytest.approx(0.20)


# ── blocked paths ──────────────────────────────────────────────────────────


class TestBlockedPaths:
    async def test_daily_cap_exceeded_blocks(self):
        user_uuid = uuid.uuid4()
        row = _Row(
            used_today_usd=Decimal("0.25"),
            used_month_usd=Decimal("0.50"),
            reset_day=date.today(),
            day_rolled=False,
            month_rolled=False,
        )
        factory, _ = _factory_returning(user_uuid, row)
        cb.set_session_factory(factory)

        decision = await cb.check_budget(
            caller_tid=42, daily_cap_usd=0.20, monthly_cap_usd=2.00
        )
        assert decision.allowed is False
        assert decision.reason == "daily_cap_exceeded"
        assert decision.remaining_usd == 0.0

    async def test_monthly_cap_takes_priority_over_daily(self):
        """Even if used_today looks fresh, a month-cap hit blocks."""
        user_uuid = uuid.uuid4()
        row = _Row(
            used_today_usd=Decimal("0.00"),
            used_month_usd=Decimal("2.00"),
            reset_day=date.today(),
            day_rolled=False,
            month_rolled=False,
        )
        factory, _ = _factory_returning(user_uuid, row)
        cb.set_session_factory(factory)

        decision = await cb.check_budget(
            caller_tid=42, daily_cap_usd=0.20, monthly_cap_usd=2.00
        )
        assert decision.allowed is False
        assert decision.reason == "monthly_cap_exceeded"

    async def test_month_rolled_resets_used_month(self):
        """month_rolled=True → stale used_month becomes 0."""
        user_uuid = uuid.uuid4()
        row = _Row(
            used_today_usd=Decimal("0.00"),
            used_month_usd=Decimal("2.00"),  # last month's exhaustion
            reset_day=date.today() - timedelta(days=35),
            day_rolled=True,
            month_rolled=True,
        )
        factory, _ = _factory_returning(user_uuid, row)
        cb.set_session_factory(factory)

        decision = await cb.check_budget(
            caller_tid=42, daily_cap_usd=0.20, monthly_cap_usd=2.00
        )
        assert decision.allowed is True
        assert decision.reason == "ok"


# ── resilience ─────────────────────────────────────────────────────────────


class TestResilience:
    async def test_db_exception_fails_closed(self):
        factory, _ = _factory_returning(RuntimeError)  # .execute() raises
        cb.set_session_factory(factory)

        decision = await cb.check_budget(
            caller_tid=42, daily_cap_usd=1.0, monthly_cap_usd=10.0
        )
        assert decision.allowed is False
        assert decision.reason == "db_unavailable"
        assert decision.remaining_usd == 0.0
