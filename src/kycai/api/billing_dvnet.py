"""dv-merchant (dv.net) webhook adapter.

Translates dv-merchant's outgoing webhook format → our internal
``BillingService.confirm_payment`` API.

The generic ``/api/billing/webhooks/usdt`` endpoint expects HMAC-SHA256 with
``X-Signature`` and a flat schema; dv-merchant uses ``SHA256(body || secret)``
with ``X-Sign`` and a nested schema with optional ``unconfirmed_`` key prefix.
We expose a separate route ``/api/billing/webhooks/dvnet`` to keep the two
verifiers decoupled.

Body format (confirmed deposit ``PaymentReceived``)::

    {
      "type": "PaymentReceived",
      "status": "completed",
      "amount": "30.00",
      "transactions": {
        "tx_id": "<uuid>", "tx_hash": "...",
        "currency": "USDT", "blockchain": "tron",
        "amount": "30.00", "amount_usd": "30.00", ...
      },
      "wallet": { "id": "...", "store_external_id": "<our invoice_id>" }
    }

For unconfirmed events (``PaymentNotConfirmed``) every key is prefixed with
``unconfirmed_``; we ack 202 and skip — only confirmed deposits trigger a
plan upgrade.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from uuid import UUID

import sqlalchemy as sa
import structlog
from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel

from kycai.billing.dvnet_verifier import verify_dvnet_signature
from kycai.billing.service import BillingService
from kycai.config import get_settings
from kycai.db.models import BillingInvoice
from kycai.observability.metrics import (
    observe_billing_error,
    observe_billing_operation,
)

router = APIRouter(prefix="/api/billing", tags=["billing-dvnet"])
log = structlog.get_logger(__name__)


class DvnetWebhookResponse(BaseModel):
    success: bool
    invoice_id: str | None = None
    skipped: str | None = None


def _strip_unconfirmed_prefix(d: dict) -> dict:
    """dv-merchant prefixes every key with ``unconfirmed_`` for unconfirmed
    events. Walk the dict and remove the prefix so we can read it uniformly.
    """
    if not isinstance(d, dict):
        return d
    out: dict = {}
    for k, v in d.items():
        nk = k[len("unconfirmed_") :] if k.startswith("unconfirmed_") else k
        out[nk] = _strip_unconfirmed_prefix(v) if isinstance(v, dict) else v
    return out


def _amount_to_minor(value: str | float | int | None, currency: str) -> int | None:
    if value is None:
        return None
    try:
        d = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    # dv-merchant stores amounts as decimal strings (e.g. "30.00"); we store
    # invoices in minor units. Currency is USD-denominated server-side.
    if currency.upper() == "USD":
        return int((d * 100).quantize(Decimal("1")))
    return None


@router.post("/webhooks/dvnet", response_model=DvnetWebhookResponse)
async def dvnet_webhook(
    request: Request,
    x_sign: str | None = Header(default=None, alias="X-Sign"),
) -> DvnetWebhookResponse:
    settings = get_settings()
    secret = settings.payments_dvnet_webhook_secret.strip()
    if not secret:
        observe_billing_operation(operation="dvnet_webhook", status="disabled")
        raise HTTPException(status_code=503, detail="dvnet webhook secret not configured")
    if not x_sign:
        observe_billing_operation(operation="dvnet_webhook", status="error")
        observe_billing_error(operation="dvnet_webhook", error_type="MissingSignature")
        raise HTTPException(status_code=401, detail="missing X-Sign")

    raw = await request.body()
    if not verify_dvnet_signature(raw, secret, x_sign):
        log.warning("dvnet_webhook_invalid_signature")
        observe_billing_operation(operation="dvnet_webhook", status="error")
        observe_billing_error(operation="dvnet_webhook", error_type="InvalidSignature")
        raise HTTPException(status_code=401, detail="invalid signature")

    try:
        payload_raw = await request.json()
    except Exception:  # noqa: BLE001
        observe_billing_error(operation="dvnet_webhook", error_type="InvalidJSON")
        raise HTTPException(status_code=400, detail="invalid json body") from None

    payload = _strip_unconfirmed_prefix(payload_raw)
    event_type = (payload.get("type") or "").strip()

    # Only act on confirmed deposits; ack everything else so dv-merchant
    # doesn't keep retrying.
    if event_type != "PaymentReceived":
        observe_billing_operation(operation="dvnet_webhook", status="skipped")
        log.info("dvnet_webhook_skipped", event_type=event_type)
        return DvnetWebhookResponse(success=True, skipped=event_type or "unknown")

    wallet = payload.get("wallet") or {}
    external_id = (wallet.get("store_external_id") or "").strip()
    if not external_id:
        observe_billing_error(operation="dvnet_webhook", error_type="MissingExternalID")
        raise HTTPException(
            status_code=400,
            detail="missing wallet.store_external_id (must equal our invoice_id)",
        )

    try:
        invoice_id = UUID(external_id)
    except ValueError as exc:
        observe_billing_error(operation="dvnet_webhook", error_type="InvalidExternalID")
        raise HTTPException(status_code=400, detail="store_external_id is not a UUID") from exc

    transactions = payload.get("transactions") or {}
    tx_id_raw = transactions.get("tx_id") or transactions.get("tx_hash")
    if not tx_id_raw:
        observe_billing_error(operation="dvnet_webhook", error_type="MissingTxId")
        raise HTTPException(status_code=400, detail="missing transactions.tx_id")
    provider_tx_id = str(tx_id_raw).strip()
    from_address = str(transactions.get("from_address") or "").strip()
    blockchain = str(transactions.get("blockchain") or "").strip()

    session_factory = getattr(request.app.state, "session_factory", None)
    if session_factory is None:
        raise HTTPException(status_code=503, detail="session factory unavailable")

    async with session_factory() as session:
        invoice = await session.scalar(
            sa.select(BillingInvoice).where(BillingInvoice.id == invoice_id)
        )
        if invoice is None:
            observe_billing_error(operation="dvnet_webhook", error_type="InvoiceNotFound")
            raise HTTPException(status_code=400, detail="invoice not found")

        amount_minor = _amount_to_minor(payload.get("amount"), invoice.currency)
        if amount_minor is None:
            observe_billing_error(operation="dvnet_webhook", error_type="InvalidAmount")
            raise HTTPException(status_code=400, detail="invalid or unsupported amount")

        svc = BillingService()
        try:
            await svc.confirm_payment(
                session,
                invoice_id=invoice_id,
                provider="dvnet",
                provider_tx_id=provider_tx_id,
                from_address=from_address or f"dvnet:{blockchain}",
                amount_minor=amount_minor,
                currency=invoice.currency,
            )
        except ValueError as exc:
            observe_billing_error(
                operation="dvnet_webhook", error_type=type(exc).__name__
            )
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await session.commit()

    observe_billing_operation(operation="dvnet_webhook", status="ok")
    log.info(
        "dvnet_webhook_confirmed",
        invoice_id=str(invoice_id),
        tx_id=provider_tx_id,
        blockchain=blockchain,
    )
    return DvnetWebhookResponse(success=True, invoice_id=str(invoice_id))
