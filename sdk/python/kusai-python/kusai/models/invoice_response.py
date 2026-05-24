from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar
from uuid import UUID

from attrs import define as _attrs_define
from attrs import field as _attrs_field

T = TypeVar("T", bound="InvoiceResponse")


@_attrs_define
class InvoiceResponse:
    """
    Attributes:
        invoice_id (UUID):
        status (str):
        amount_minor (int):
        currency (str):
        plan_code (str):
    """

    invoice_id: UUID
    status: str
    amount_minor: int
    currency: str
    plan_code: str
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        invoice_id = str(self.invoice_id)

        status = self.status

        amount_minor = self.amount_minor

        currency = self.currency

        plan_code = self.plan_code

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "invoice_id": invoice_id,
                "status": status,
                "amount_minor": amount_minor,
                "currency": currency,
                "plan_code": plan_code,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        invoice_id = UUID(d.pop("invoice_id"))

        status = d.pop("status")

        amount_minor = d.pop("amount_minor")

        currency = d.pop("currency")

        plan_code = d.pop("plan_code")

        invoice_response = cls(
            invoice_id=invoice_id,
            status=status,
            amount_minor=amount_minor,
            currency=currency,
            plan_code=plan_code,
        )

        invoice_response.additional_properties = d
        return invoice_response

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
