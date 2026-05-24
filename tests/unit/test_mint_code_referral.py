"""mint_code stores pending_referral_code on the AccessCode row.

This is the storage end of the beta-bot bridge: the HTTP endpoint
threads referral_code into mint_code, and mint_code is responsible
for normalising + persisting it on the access_codes row that the user
later redeems in the main bot.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from kycai.access.codes import mint_code


def _capturing_session() -> tuple[AsyncMock, list]:
    added: list = []
    session = AsyncMock()
    session.add = MagicMock(side_effect=added.append)
    session.flush = AsyncMock()
    return session, added


@pytest.mark.asyncio
async def test_mint_persists_normalised_referral_code() -> None:
    session, added = _capturing_session()
    await mint_code(
        session,
        admin_tid=0,
        max_uses=1,
        pending_referral_code="  abcd1234  ",
    )
    assert len(added) == 1
    assert added[0].pending_referral_code == "ABCD1234"


@pytest.mark.asyncio
async def test_mint_treats_empty_referral_as_none() -> None:
    session, added = _capturing_session()
    await mint_code(
        session,
        admin_tid=0,
        max_uses=1,
        pending_referral_code="   ",
    )
    assert added[0].pending_referral_code is None


@pytest.mark.asyncio
async def test_mint_default_pending_referral_is_none() -> None:
    session, added = _capturing_session()
    await mint_code(session, admin_tid=0, max_uses=1)
    assert added[0].pending_referral_code is None
    assert added[0].pending_referral_applied_at is None
