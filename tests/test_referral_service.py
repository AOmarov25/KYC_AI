from __future__ import annotations

import uuid

import pytest

from kycai.db.models import ReferralStatus
from kycai.referrals.service import ReferralService


def test_new_referral_code_format() -> None:
    svc = ReferralService()
    code = svc._new_code()
    assert 1 <= len(code) <= 10
    assert code.isalnum()
    assert code.upper() == code


@pytest.mark.asyncio
async def test_apply_code_rejects_empty() -> None:
    class _S:
        async def scalar(self, *_args, **_kwargs):
            return None

    svc = ReferralService()
    user = type("U", (), {"id": "u1"})()
    with pytest.raises(ValueError, match="empty code"):
        await svc.apply_code(_S(), user, "   ")


@pytest.mark.asyncio
async def test_qualify_referral_not_found() -> None:
    class _S:
        async def scalar(self, *_args, **_kwargs):
            return None

    svc = ReferralService()
    with pytest.raises(ValueError, match="not found"):
        await svc.qualify_referral(_S(), uuid.uuid4())


@pytest.mark.asyncio
async def test_qualify_referral_idempotent_for_qualified() -> None:
    ref = type(
        "R",
        (),
        {
            "id": uuid.uuid4(),
            "status": ReferralStatus.qualified,
        },
    )()

    class _S:
        async def scalar(self, *_args, **_kwargs):
            return ref

    svc = ReferralService()
    out = await svc.qualify_referral(_S(), ref.id)
    assert out is ref


@pytest.mark.asyncio
async def test_qualify_for_referee_returns_none_when_no_pending() -> None:
    class _S:
        async def scalar(self, *_args, **_kwargs):
            return None

    svc = ReferralService()
    assert await svc.qualify_for_referee(_S(), "u-referee") is None
