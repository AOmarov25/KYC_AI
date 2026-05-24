"""Billing domain DTOs (skeleton)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class PaymentEvent:
    provider: str
    provider_tx_id: str
    from_address: str
    invoice_id: str
    amount: str
    currency: str
    network: str
    confirmations: int
    timestamp: int
