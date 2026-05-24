from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

T = TypeVar("T", bound="VaultApiUsage")


@_attrs_define
class VaultApiUsage:
    """Current-window counters: rpm (this minute), rpd (today), tpd (today).

    Attributes:
        rpm (int | Unset):  Default: 0.
        rpd (int | Unset):  Default: 0.
        tpd (int | Unset):  Default: 0.
    """

    rpm: int | Unset = 0
    rpd: int | Unset = 0
    tpd: int | Unset = 0
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        rpm = self.rpm

        rpd = self.rpd

        tpd = self.tpd

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update({})
        if rpm is not UNSET:
            field_dict["rpm"] = rpm
        if rpd is not UNSET:
            field_dict["rpd"] = rpd
        if tpd is not UNSET:
            field_dict["tpd"] = tpd

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        rpm = d.pop("rpm", UNSET)

        rpd = d.pop("rpd", UNSET)

        tpd = d.pop("tpd", UNSET)

        vault_api_usage = cls(
            rpm=rpm,
            rpd=rpd,
            tpd=tpd,
        )

        vault_api_usage.additional_properties = d
        return vault_api_usage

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
