from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar
from uuid import UUID

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

T = TypeVar("T", bound="PaymentWebhookRequest")


@_attrs_define
class PaymentWebhookRequest:
    """
    Attributes:
        invoice_id (UUID):
        provider (str):
        network (str):
        to_address (str):
        from_address (str):
        amount_minor (int):
        currency (str):
        timestamp (int):
        confirmations (int | Unset):  Default: 0.
        retry_attempt (int | Unset):  Default: 1.
    """

    invoice_id: UUID
    provider: str
    network: str
    to_address: str
    from_address: str
    amount_minor: int
    currency: str
    timestamp: int
    confirmations: int | Unset = 0
    retry_attempt: int | Unset = 1
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        invoice_id = str(self.invoice_id)

        provider = self.provider

        network = self.network

        to_address = self.to_address

        from_address = self.from_address

        amount_minor = self.amount_minor

        currency = self.currency

        timestamp = self.timestamp

        confirmations = self.confirmations

        retry_attempt = self.retry_attempt

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "invoice_id": invoice_id,
                "provider": provider,
                "network": network,
                "to_address": to_address,
                "from_address": from_address,
                "amount_minor": amount_minor,
                "currency": currency,
                "timestamp": timestamp,
            }
        )
        if confirmations is not UNSET:
            field_dict["confirmations"] = confirmations
        if retry_attempt is not UNSET:
            field_dict["retry_attempt"] = retry_attempt

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        invoice_id = UUID(d.pop("invoice_id"))

        provider = d.pop("provider")

        network = d.pop("network")

        to_address = d.pop("to_address")

        from_address = d.pop("from_address")

        amount_minor = d.pop("amount_minor")

        currency = d.pop("currency")

        timestamp = d.pop("timestamp")

        confirmations = d.pop("confirmations", UNSET)

        retry_attempt = d.pop("retry_attempt", UNSET)

        payment_webhook_request = cls(
            invoice_id=invoice_id,
            provider=provider,
            network=network,
            to_address=to_address,
            from_address=from_address,
            amount_minor=amount_minor,
            currency=currency,
            timestamp=timestamp,
            confirmations=confirmations,
            retry_attempt=retry_attempt,
        )

        payment_webhook_request.additional_properties = d
        return payment_webhook_request

    @property
    def additional_keys(self) -> list[str]:
        return list(self.additional_properties.keys())

    def __getitem__(self, key: str) -> Any:
        return self.additional_properties[key]

    def __setitem__(self, key: str, value: Any) -> None:
        self.additional_properties[key] = value

    def __delitem__(self, key: str) -> None:
        del self.additional_properties[key]

    def __contains__(self, key: str) -> bool:
        return key in self.additional_properties
