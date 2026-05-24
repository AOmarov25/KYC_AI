"""Billing API endpoints (invoices + webhook callback)."""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

import structlog
from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, Field

from kycai.api.auth import require_api_auth
from kycai.billing.service import BillingService
from kycai.billing.webhook import (
    PaymentWebhookVerifier,
    retry_delay_seconds,
    verify_timestamp_window,
)
from kycai.config import get_settings
from kycai.observability.metrics import observe_billing_error, observe_billing_operation
from kycai.referrals.service import ReferralService

router = APIRouter(prefix="/api/billing", tags=["billing"])
log = structlog.get_logger(__name__)


class CreateInvoiceRequest(BaseModel):
    plan_code: str = Field(min_length=1, max_length=64)


class InvoiceResponse(BaseModel):
    invoice_id: UUID
    status: str
    amount_minor: int
    currency: str
    plan_code: str


class PaymentWebhookRequest(BaseModel):
    invoice_id: UUID
    provider: str
    network: str
    to_address: str
    from_address: str
    amount_minor: int
    currency: str
    confirmations: int = 0
    retry_attempt: int = 1
    timestamp: int


class PaymentWebhookResponse(BaseModel):
    status: str
    invoice_id: UUID
    idempotent_replay: bool
    retry_after_seconds: int | None = None


def _expected_wallet_for_network(settings, network: str) -> str:
    normalized = network.strip().lower()
    if normalized == "trc20":
        return settings.payments_usdt_trc20_wallet.strip()
    if normalized == "erc20":
        return settings.payments_usdt_erc20_wallet.strip()
    if normalized in ("btc", "bitcoin"):
        return settings.payments_btc_wallet.strip()
    if normalized in ("ltc", "litecoin"):
        return settings.payments_ltc_wallet.strip()
    if normalized in ("sol", "solana"):
        return settings.payments_sol_wallet.strip()
    if normalized in ("xrp", "ripple"):
        return settings.payments_xrp_wallet.strip()
    if normalized in ("bnb", "bsc"):
        return settings.payments_bnb_wallet.strip()
    return ""


@router.post("/invoices", response_model=InvoiceResponse)
async def create_invoice(
    payload: CreateInvoiceRequest,
    request: Request,
    authorization: str | None = Header(default=None),
) -> InvoiceResponse:
    auth = require_api_auth(authorization, required_scopes={"billing:write"})
    session_factory = getattr(request.app.state, "session_factory", None)
    if session_factory is None:
        raise HTTPException(status_code=503, detail="session factory unavailable")

    svc = BillingService()
    try:
        async with session_factory() as session:
            inv = await svc.create_invoice(
                session, user_tid=auth.user_tid, plan_code=payload.plan_code
            )
    except ValueError as exc:
        observe_billing_operation(operation="create_invoice", status="error")
        observe_billing_error(operation="create_invoice", error_type=type(exc).__name__)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    observe_billing_operation(operation="create_invoice", status="ok")

    return InvoiceResponse(
        invoice_id=inv.invoice_id,
        status=inv.status,
        amount_minor=inv.amount_minor,
        currency=inv.currency,
        plan_code=inv.plan_code,
    )


@router.post("/webhooks/usdt", response_model=PaymentWebhookResponse)
async def usdt_webhook(
    payload: PaymentWebhookRequest,
    request: Request,
    x_signature: str | None = Header(default=None),
    x_tx_id: str | None = Header(default=None),
) -> PaymentWebhookResponse:
    settings = get_settings()
    if not settings.payments_usdt_enabled:
        observe_billing_operation(operation="usdt_webhook", status="disabled")
        raise HTTPException(status_code=404, detail="usdt payments disabled")
    secret = settings.payments_usdt_webhook_secret.strip()
    if not secret:
        raise HTTPException(status_code=503, detail="webhook secret is not configured")
    if not x_signature:
        log.warning("billing_webhook_rejected", reason="missing_signature")
        observe_billing_operation(operation="usdt_webhook", status="error")
        observe_billing_error(operation="usdt_webhook", error_type="MissingSignature")
        raise HTTPException(status_code=401, detail="missing signature")
    if not x_tx_id:
        log.warning("billing_webhook_rejected", reason="missing_tx_id")
        observe_billing_operation(operation="usdt_webhook", status="error")
        observe_billing_error(operation="usdt_webhook", error_type="MissingTxId")
        raise HTTPException(status_code=400, detail="missing X-Tx-ID")
    if payload.retry_attempt > settings.payments_webhook_retry_max_attempts:
        log.warning(
            "billing_webhook_rejected", reason="retry_limit_exceeded", attempt=payload.retry_attempt
        )
        observe_billing_operation(operation="usdt_webhook", status="error")
        observe_billing_error(operation="usdt_webhook", error_type="RetryLimitExceeded")
        raise HTTPException(status_code=400, detail="retry limit exceeded")
    expected_wallet = _expected_wallet_for_network(settings, payload.network)
    if not expected_wallet:
        observe_billing_operation(operation="usdt_webhook", status="error")
        observe_billing_error(operation="usdt_webhook", error_type="UnsupportedNetwork")
        raise HTTPException(status_code=400, detail="unsupported network")
    if payload.to_address.strip() != expected_wallet:
        observe_billing_operation(operation="usdt_webhook", status="error")
        observe_billing_error(operation="usdt_webhook", error_type="WrongWallet")
        raise HTTPException(status_code=400, detail="wrong destination wallet")

    raw = await request.body()
    verifier = PaymentWebhookVerifier(secret)
    if not verifier.verify(raw, x_signature):
        log.warning("billing_webhook_rejected", reason="invalid_signature", tx_id=x_tx_id)
        observe_billing_operation(operation="usdt_webhook", status="error")
        observe_billing_error(operation="usdt_webhook", error_type="InvalidSignature")
        raise HTTPException(status_code=401, detail="invalid signature")
    if not verify_timestamp_window(payload.timestamp):
        log.warning("billing_webhook_rejected", reason="stale_callback", tx_id=x_tx_id)
        observe_billing_operation(operation="usdt_webhook", status="error")
        observe_billing_error(operation="usdt_webhook", error_type="StaleCallback")
        raise HTTPException(status_code=401, detail="stale callback")
    if payload.confirmations < settings.payments_usdt_required_confirmations:
        retry_after = retry_delay_seconds(payload.retry_attempt + 1)
        log.info(
            "billing_webhook_pending_confirmations",
            tx_id=x_tx_id,
            confirmations=payload.confirmations,
            required=settings.payments_usdt_required_confirmations,
            retry_after_s=retry_after,
        )
        observe_billing_operation(operation="usdt_webhook", status="pending_confirmations")
        return PaymentWebhookResponse(
            status="pending_confirmations",
            invoice_id=payload.invoice_id,
            idempotent_replay=False,
            retry_after_seconds=retry_after,
        )

    session_factory = getattr(request.app.state, "session_factory", None)
    if session_factory is None:
        raise HTTPException(status_code=503, detail="session factory unavailable")

    svc = BillingService()
    try:
        async with session_factory() as session:
            invoice, _tx, created = await svc.confirm_payment(
                session,
                invoice_id=payload.invoice_id,
                provider=payload.provider,
                provider_tx_id=x_tx_id,
                from_address=payload.from_address,
                amount_minor=payload.amount_minor,
                currency=payload.currency,
            )
    except ValueError as exc:
        log.warning("billing_webhook_processing_failed", tx_id=x_tx_id, error=str(exc))
        observe_billing_operation(operation="usdt_webhook", status="error")
        observe_billing_error(operation="usdt_webhook", error_type=type(exc).__name__)
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    status = "paid" if created else "already_processed"
    if invoice.paid_at is None and created:
        invoice.paid_at = datetime.now(timezone.utc)
    if created:
        async with session_factory() as session:
            await ReferralService().qualify_for_referee(session, invoice.user_id)
            await session.commit()
    observe_billing_operation(operation="usdt_webhook", status="ok" if created else "replay")

    return PaymentWebhookResponse(
        status=status,
        invoice_id=invoice.id,
        idempotent_replay=not created,
    )
