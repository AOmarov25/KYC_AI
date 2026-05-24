"""Regression: ReferralService methods must NOT call session.commit.

Phase-3 of the referral-bridge plan moved transaction control to the
caller so referral writes can compose with ``activate_code``'s outer
transaction. Any future contributor reaching for ``await session.commit()``
inside the service breaks the contract; these tests pin it down.
"""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock

import pytest

from kycai.db.models import (
    Referral,
    ReferralStatus,
    UserReferralCode,
)
from kycai.referrals.service import ReferralService


class _StubSession:
    """Bare-minimum AsyncSession look-alike that records commits."""

    def __init__(self, scalar_responses: list) -> None:
        self._scalars = list(scalar_responses)
        self._added: list = []
        self.commit = AsyncMock()
        self.flush = AsyncMock()
        self.refresh = AsyncMock()
        self.rollback = AsyncMock()

    async def scalar(self, *_args, **_kwargs):
        return self._scalars.pop(0) if self._scalars else None

    def add(self, obj) -> None:
        self._added.append(obj)


@pytest.mark.asyncio
async def test_ensure_referral_code_does_not_commit() -> None:
    sess = _StubSession(
        scalar_responses=[
            None,  # initial lookup: no existing code
            None,  # uniqueness probe: no collision
        ]
    )
    user = type("U", (), {"id": uuid.uuid4()})()

    code = await ReferralService().ensure_referral_code(sess, user)
    assert isinstance(code, str)
    sess.commit.assert_not_called()
    sess.flush.assert_awaited()


@pytest.mark.asyncio
async def test_apply_code_does_not_commit() -> None:
    referrer_id = uuid.uuid4()
    referee_id = uuid.uuid4()
    ref_code = UserReferralCode(
        user_id=referrer_id, referral_code="ABCDEF", is_active=True
    )
    sess = _StubSession(
        scalar_responses=[
            ref_code,  # code lookup → match
            None,  # referee uniqueness check → no prior referral
        ]
    )
    user = type("U", (), {"id": referee_id})()

    out = await ReferralService().apply_code(sess, user, "abcdef")
    assert isinstance(out, Referral)
    sess.commit.assert_not_called()
    sess.flush.assert_awaited()


@pytest.mark.asyncio
async def test_qualify_referral_does_not_commit_when_already_qualified() -> None:
    """Idempotent fast-path: short-circuits BEFORE any state change."""
    referral = Referral(
        id=uuid.uuid4(),
        referrer_user_id=uuid.uuid4(),
        referee_user_id=uuid.uuid4(),
        referral_code="X",
        status=ReferralStatus.qualified,
    )
    sess = _StubSession(scalar_responses=[referral])
    out = await ReferralService().qualify_referral(sess, referral.id)
    assert out is referral
    sess.commit.assert_not_called()
