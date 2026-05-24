"""Billing service for invoice creation and payment callbacks."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import UUID

import sqlalchemy as sa
import structlog
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from kycai.db.models import BillingInvoice, BillingPlan, BillingTransaction, User

log = structlog.get_logger(__name__)


@dataclass(slots=True)
class InvoiceDTO:
    invoice_id: UUID
    status: str
    amount_minor: int
    currency: str
    plan_code: str


class BillingService:
    async def create_invoice(
        self,
        session: AsyncSession,
        *,
        user_tid: int,
        plan_code: str,
    ) -> InvoiceDTO:
        user = await session.scalar(sa.select(User).where(User.telegram_id == user_tid))
        if user is None:
            user = User(telegram_id=user_tid)
            session.add(user)
            await session.flush()

        plan = await session.scalar(
            sa.select(BillingPlan).where(
                BillingPlan.code == plan_code, BillingPlan.active.is_(True)
            )
        )
        if plan is None:
            raise ValueError(f"unknown or inactive billing plan: {plan_code}")

        inv = BillingInvoice(
            user_id=user.id,
            plan_id=plan.id,
            status="pending",
            amount_minor=plan.price_minor,
            currency=plan.currency,
        )
        session.add(inv)
        await session.commit()
        await session.refresh(inv)

        return InvoiceDTO(
            invoice_id=inv.id,
            status=inv.status,
            amount_minor=inv.amount_minor,
            currency=inv.currency,
            plan_code=plan.code,
        )

    async def confirm_payment(
        self,
        session: AsyncSession,
        *,
        invoice_id: UUID,
        provider: str,
        provider_tx_id: str,
        from_address: str,
        amount_minor: int,
        currency: str,
        status: str = "paid",
    ) -> tuple[BillingInvoice, BillingTransaction, bool]:
        invoice = await session.get(BillingInvoice, invoice_id)
        if invoice is None:
            raise ValueError("invoice not found")

        # strict equality checks
        if amount_minor != invoice.amount_minor or currency != invoice.currency:
            raise ValueError("amount/currency mismatch")

        tx = BillingTransaction(
            invoice_id=invoice.id,
            provider=provider,
            provider_tx_id=provider_tx_id,
            from_address=from_address,
            status=status,
            amount_minor=amount_minor,
            currency=currency,
        )
        session.add(tx)
        created = True
        try:
            await session.flush()
        except IntegrityError as err:
            await session.rollback()
            tx = await session.scalar(
                sa.select(BillingTransaction).where(
                    BillingTransaction.provider == provider,
                    BillingTransaction.provider_tx_id == provider_tx_id,
                    BillingTransaction.from_address == from_address,
                )
            )
            if tx is None:
                raise
            invoice = await session.get(BillingInvoice, tx.invoice_id)
            if invoice is None:
                raise ValueError("invoice not found") from err
            return invoice, tx, False

        invoice.status = "paid"
        invoice.paid_at = datetime.now(timezone.utc)

        # Phase 12: delegate tier mutation + SubscriptionEvent logging
        # to the canonical tier_upgrade flow. Idempotent — if the user
        # is already on the invoice's plan (replayed webhook), nothing
        # changes and no event row is emitted. Errors are swallowed
        # here: webhook processing must still commit the invoice.paid
        # state even if the tier change misfires, so the admin surface
        # can reconcile manually. An ERROR log is emitted with enough
        # context for that reconciliation.
        from kycai.billing.tier_upgrade import (
            TierUpgradeError,
            handle_invoice_paid,
        )

        try:
            await handle_invoice_paid(
                session,
                invoice_id=invoice.id,
                event_metadata={"provider": provider, "provider_tx_id": provider_tx_id},
            )
        except TierUpgradeError as exc:
            log.error(
                "billing_tier_upgrade_failed",
                invoice_id=str(invoice.id),
                user_id=str(invoice.user_id),
                error=str(exc),
            )

        await session.commit()
        return invoice, tx, created
