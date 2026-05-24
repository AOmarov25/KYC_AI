"""Tier upgrade primitives — Phase 12.

Central surface for "a user's plan changed" business logic. Two
entry points:

:func:`upgrade_user_tier`
    Atomic: load user → validate new plan → mutate ``user.plan`` →
    create :class:`SubscriptionEvent` audit row → flush (caller commits).
    Raises :class:`TierUpgradeError` on validation failures (unknown
    plan, unknown user, plan not yet Postgres-enum-settable).

:func:`handle_invoice_paid`
    Idempotent wrapper around the above: called from
    :meth:`kycai.billing.service.BillingService.confirm_payment`
    after the webhook's HMAC passes and the invoice has been moved to
    ``status='paid'``. Loads the invoice, resolves its plan code from
    ``billing_plans``, and delegates to ``upgrade_user_tier``. Returns
    early (no-op) if the invoice is already paid AND the user is
    already on the target plan — the webhook retry semantics require
    idempotency.

Design notes
------------
* The two functions **do not commit**. They flush (so the event row is
  visible to subsequent statements in the same transaction) and leave
  commit control to the caller. ``confirm_payment`` commits once at
  the end of its own flow, so the plan change + event + invoice
  ``status='paid'`` all land atomically.
* ``UserPlan`` is a Postgres enum with only ``{free, pro}`` as of
  Phase 12. Passing ``zeroclaw`` or ``enterprise`` raises
  :class:`TierUpgradeError` with a pointer to the migration that
  would extend the enum — rather than silently downgrading to the
  string literal (which Postgres would reject anyway).
* ``event_metadata`` JSONB column is used for provider-specific
  context: transaction hash for paid events, admin actor id for
  manual upgrades, automation rule name for auto-expire cron. Free
  form; validated per-caller, not here.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import UUID

import sqlalchemy as sa
import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from kycai.config.plans import PLANS
from kycai.db.models import (
    BillingInvoice,
    BillingPlan,
    SubscriptionEvent,
    User,
    UserPlan,
)
from kycai.observability.metrics import (
    inc_invoice_paid,
    inc_plan_upgrade,
)

log = structlog.get_logger(__name__)


class TierUpgradeError(Exception):
    """Raised when a tier upgrade can't be completed."""


# Plans that the `user_plan` Postgres enum can currently hold. The
# application-level PLANS config has a wider set (zeroclaw, enterprise)
# but those require an enum extension migration before they can be
# persisted. Keep this in sync with the enum when adding new tiers.
_DB_SETTABLE_PLANS: frozenset[str] = frozenset(p.value for p in UserPlan)


def _classify_transition(old_plan: str, new_plan: str) -> str:
    """Return the ``event_type`` string for an old → new plan move.

    Uses the plan's position in ``PLANS`` as a rough ordering: plans
    earlier in the dict are treated as "lower" tiers. If either plan
    is unknown or the two are equal, falls back to ``plan_changed``.
    """
    if old_plan == new_plan:
        return "plan_changed"
    order = list(PLANS.keys())
    try:
        old_idx = order.index(old_plan)
        new_idx = order.index(new_plan)
    except ValueError:
        return "plan_changed"
    if new_idx > old_idx:
        return "plan_upgraded"
    return "plan_downgraded"


async def upgrade_user_tier(
    session: AsyncSession,
    *,
    user_id: UUID,
    new_plan: str,
    invoice_id: UUID | None = None,
    event_metadata: dict[str, Any] | None = None,
    event_type: str | None = None,
) -> tuple[User, SubscriptionEvent]:
    """Change *user_id*'s plan to *new_plan*, logging a SubscriptionEvent.

    Does NOT commit — caller is responsible for transaction lifecycle.

    :raises TierUpgradeError: when *new_plan* isn't in :data:`PLANS`,
        or isn't settable on ``users.plan`` in the current DB schema,
        or the user doesn't exist.
    """
    if new_plan not in PLANS:
        raise TierUpgradeError(f"unknown plan: {new_plan!r} (known: {list(PLANS.keys())})")
    if new_plan not in _DB_SETTABLE_PLANS:
        raise TierUpgradeError(
            f"plan {new_plan!r} not yet settable on users.plan — extend the "
            "Postgres user_plan enum in a new migration before selling this tier"
        )

    user = await session.get(User, user_id)
    if user is None:
        raise TierUpgradeError(f"user {user_id} not found")

    old_plan = user.plan.value if isinstance(user.plan, UserPlan) else str(user.plan)
    user.plan = UserPlan(new_plan)

    evt = SubscriptionEvent(
        user_id=user_id,
        invoice_id=invoice_id,
        event_type=event_type or _classify_transition(old_plan, new_plan),
        old_plan=old_plan,
        new_plan=new_plan,
        event_metadata=event_metadata,
    )
    session.add(evt)
    await session.flush()

    inc_plan_upgrade(from_plan=old_plan, to_plan=new_plan)

    log.info(
        "tier_upgrade",
        user_id=str(user_id),
        old_plan=old_plan,
        new_plan=new_plan,
        invoice_id=str(invoice_id) if invoice_id else None,
        event_type=evt.event_type,
    )
    return user, evt


async def handle_invoice_paid(
    session: AsyncSession,
    *,
    invoice_id: UUID,
    event_metadata: dict[str, Any] | None = None,
    bot: Any | None = None,
) -> tuple[User, BillingInvoice, SubscriptionEvent | None]:
    """Apply the side-effects of an invoice entering ``status='paid'``.

    Idempotent: if the target user is already on the invoice's plan
    (replay scenario from a retried webhook), returns without emitting
    a SubscriptionEvent.

    If *bot* is provided and an upgrade actually took place, sends a
    best-effort Telegram DM to the user via
    :func:`kycai.billing.notifications.notify_plan_upgraded`.
    Notification failures are logged but do not raise — the user can
    always check ``/plan`` to see the current state.

    :raises TierUpgradeError: invoice not found, plan not found, user
        not found, or the invoice's plan is not DB-settable.
    """
    invoice = await session.get(BillingInvoice, invoice_id)
    if invoice is None:
        raise TierUpgradeError(f"invoice {invoice_id} not found")

    plan_code = await session.scalar(
        sa.select(BillingPlan.code).where(BillingPlan.id == invoice.plan_id)
    )
    if plan_code is None:
        raise TierUpgradeError(f"plan for invoice {invoice_id} not found")

    user = await session.get(User, invoice.user_id)
    if user is None:
        raise TierUpgradeError(f"user {invoice.user_id} (from invoice {invoice_id}) not found")

    current_plan = user.plan.value if isinstance(user.plan, UserPlan) else str(user.plan)
    if current_plan == plan_code:
        log.info(
            "handle_invoice_paid_noop_idempotent",
            invoice_id=str(invoice_id),
            user_id=str(user.id),
            plan=plan_code,
        )
        return user, invoice, None

    meta: dict[str, Any] = {"trigger": "invoice_paid", "invoice_id": str(invoice_id)}
    if event_metadata:
        meta.update(event_metadata)

    if invoice.paid_at is None:
        invoice.paid_at = datetime.now(timezone.utc)

    user, evt = await upgrade_user_tier(
        session,
        user_id=user.id,
        new_plan=plan_code,
        invoice_id=invoice_id,
        event_metadata=meta,
    )

    method = (event_metadata or {}).get("provider", "unknown") if event_metadata else "unknown"
    inc_invoice_paid(plan=plan_code, method=method)

    if bot is not None:
        # Lazy import to keep this module importable without aiogram
        # (notifications module only imports structlog).
        from kycai.billing.notifications import notify_plan_upgraded

        await notify_plan_upgraded(
            bot,
            telegram_id=user.telegram_id,
            old_plan=current_plan,
            new_plan=plan_code,
        )

    return user, invoice, evt
