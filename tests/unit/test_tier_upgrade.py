"""Unit tests for :mod:`kycai.billing.tier_upgrade` (Phase 12).

Pure-unit tests using ``AsyncMock`` stand-ins for the SQLAlchemy
session. We assert behaviour, not DB state, so these run in ~tens of
milliseconds and don't need a real Postgres.
"""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from kycai.billing.tier_upgrade import (
    TierUpgradeError,
    _classify_transition,
    handle_invoice_paid,
    upgrade_user_tier,
)
from kycai.db.models import BillingInvoice, SubscriptionEvent, User, UserPlan


def _mk_session(user: User | None = None, plan_code: str | None = None, invoice: BillingInvoice | None = None) -> MagicMock:
    """Build an AsyncMock session that serves the 3 reads tier_upgrade uses.

    * ``session.get(User, user_id)`` → *user*
    * ``session.get(BillingInvoice, invoice_id)`` → *invoice*
    * ``session.scalar(SELECT BillingPlan.code WHERE id=...)`` → *plan_code*
    """
    session = MagicMock()
    session.add = MagicMock()
    session.flush = AsyncMock()

    async def _get(cls, pk):  # type: ignore[no-untyped-def]
        if cls is User:
            return user
        if cls is BillingInvoice:
            return invoice
        return None

    session.get = AsyncMock(side_effect=_get)
    session.scalar = AsyncMock(return_value=plan_code)
    return session


def _mk_user(plan: str = "free") -> User:
    u = User()
    u.id = uuid4()
    u.telegram_id = 12345
    u.plan = UserPlan(plan)
    return u


def _mk_invoice(user_id=None, plan_id=None, paid_at=None, status: str = "paid") -> BillingInvoice:
    inv = BillingInvoice()
    inv.id = uuid4()
    inv.user_id = user_id or uuid4()
    inv.plan_id = plan_id or uuid4()
    inv.status = status
    inv.amount_minor = 3000
    inv.currency = "USD"
    inv.paid_at = paid_at
    return inv


# ── _classify_transition ────────────────────────────────────────────────────


def test_classify_free_to_pro_is_upgrade() -> None:
    assert _classify_transition("free", "pro") == "plan_upgraded"


def test_classify_pro_to_free_is_downgrade() -> None:
    assert _classify_transition("pro", "free") == "plan_downgraded"


def test_classify_same_plan_is_changed() -> None:
    assert _classify_transition("pro", "pro") == "plan_changed"


def test_classify_unknown_plan_falls_back() -> None:
    assert _classify_transition("free", "mystery") == "plan_changed"


# ── upgrade_user_tier ───────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_upgrade_user_tier_unknown_plan_raises() -> None:
    session = _mk_session()
    with pytest.raises(TierUpgradeError, match="unknown plan"):
        await upgrade_user_tier(session, user_id=uuid4(), new_plan="ultra")


@pytest.mark.asyncio
async def test_upgrade_user_tier_plan_not_db_settable_raises() -> None:
    # Original contract: plans in PLANS config but not in the Postgres
    # user_plan enum must raise TierUpgradeError. Alembic 0014 added
    # zeroclaw + enterprise to the enum, so every PLANS entry is now
    # DB-settable and the contract is vacuous until a new tier lands
    # in PLANS ahead of its migration. Exercise the guard with a
    # synthetic plan injected into PLANS + PlanCost registries.
    from kycai.config import plans as plans_mod
    from kycai.billing import tier_upgrade as tu_mod

    fake = "future-tier-preview"
    plans_mod.PLANS[fake] = {"rate": {}, "vault": {}, "vault_api": {}}
    try:
        session = _mk_session(user=_mk_user("free"))
        with pytest.raises(TierUpgradeError, match="not yet settable"):
            await upgrade_user_tier(session, user_id=uuid4(), new_plan=fake)
    finally:
        plans_mod.PLANS.pop(fake, None)
        tu_mod.PLANS.pop(fake, None)


@pytest.mark.asyncio
async def test_upgrade_user_tier_unknown_user_raises() -> None:
    session = _mk_session(user=None)
    with pytest.raises(TierUpgradeError, match="user .* not found"):
        await upgrade_user_tier(session, user_id=uuid4(), new_plan="pro")


@pytest.mark.asyncio
async def test_upgrade_user_tier_free_to_pro_happy_path() -> None:
    user = _mk_user("free")
    session = _mk_session(user=user)

    result_user, evt = await upgrade_user_tier(
        session,
        user_id=user.id,
        new_plan="pro",
        event_metadata={"source": "test"},
    )

    assert result_user is user
    assert user.plan == UserPlan.pro
    assert isinstance(evt, SubscriptionEvent)
    assert evt.user_id == user.id
    assert evt.event_type == "plan_upgraded"
    assert evt.old_plan == "free"
    assert evt.new_plan == "pro"
    assert evt.event_metadata == {"source": "test"}
    session.add.assert_called_once_with(evt)
    session.flush.assert_awaited_once()


@pytest.mark.asyncio
async def test_upgrade_user_tier_explicit_event_type_override() -> None:
    user = _mk_user("free")
    session = _mk_session(user=user)
    _, evt = await upgrade_user_tier(
        session,
        user_id=user.id,
        new_plan="pro",
        event_type="plan_renewed",
    )
    assert evt.event_type == "plan_renewed"


# ── handle_invoice_paid ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_handle_invoice_paid_invoice_not_found_raises() -> None:
    session = _mk_session(invoice=None)
    with pytest.raises(TierUpgradeError, match="invoice .* not found"):
        await handle_invoice_paid(session, invoice_id=uuid4())


@pytest.mark.asyncio
async def test_handle_invoice_paid_plan_not_found_raises() -> None:
    inv = _mk_invoice()
    session = _mk_session(invoice=inv, plan_code=None)
    with pytest.raises(TierUpgradeError, match="plan .* not found"):
        await handle_invoice_paid(session, invoice_id=inv.id)


@pytest.mark.asyncio
async def test_handle_invoice_paid_user_not_found_raises() -> None:
    inv = _mk_invoice()
    session = _mk_session(invoice=inv, plan_code="pro", user=None)
    with pytest.raises(TierUpgradeError, match="user .* .from invoice"):
        await handle_invoice_paid(session, invoice_id=inv.id)


@pytest.mark.asyncio
async def test_handle_invoice_paid_idempotent_on_same_plan() -> None:
    user = _mk_user("pro")
    inv = _mk_invoice(user_id=user.id, paid_at=datetime.now(timezone.utc))
    session = _mk_session(invoice=inv, plan_code="pro", user=user)

    result_user, result_inv, evt = await handle_invoice_paid(session, invoice_id=inv.id)

    assert evt is None
    assert result_user is user
    assert result_inv is inv
    # No event was created, no flush was called.
    session.add.assert_not_called()
    session.flush.assert_not_called()


@pytest.mark.asyncio
async def test_handle_invoice_paid_sets_paid_at_and_upgrades() -> None:
    user = _mk_user("free")
    inv = _mk_invoice(user_id=user.id, paid_at=None)
    session = _mk_session(invoice=inv, plan_code="pro", user=user)

    result_user, result_inv, evt = await handle_invoice_paid(
        session,
        invoice_id=inv.id,
        event_metadata={"ref": "test"},
    )

    assert result_user is user
    assert user.plan == UserPlan.pro
    assert inv.paid_at is not None  # set by handle_invoice_paid
    assert evt is not None
    assert evt.event_type == "plan_upgraded"
    # event_metadata is merged: handler adds trigger+invoice_id, caller adds ref
    assert evt.event_metadata["trigger"] == "invoice_paid"
    assert evt.event_metadata["invoice_id"] == str(inv.id)
    assert evt.event_metadata["ref"] == "test"
