from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

T = TypeVar("T", bound="VaultApiLimits")


@_attrs_define
class VaultApiLimits:
    """Explicit limit payload (``None`` on every field for enterprise).

    Attributes:
        rpm (int | None | Unset):
        rpm_burst (int | None | Unset):
        rpd (int | None | Unset):
        tpd (int | None | Unset):
    """

    rpm: int | None | Unset = UNSET
    rpm_burst: int | None | Unset = UNSET
    rpd: int | None | Unset = UNSET
    tpd: int | None | Unset = UNSET
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        rpm: int | None | Unset
        if isinstance(self.rpm, Unset):
            rpm = UNSET
        else:
            rpm = self.rpm

        rpm_burst: int | None | Unset
        if isinstance(self.rpm_burst, Unset):
            rpm_burst = UNSET
        else:
            rpm_burst = self.rpm_burst

        rpd: int | None | Unset
        if isinstance(self.rpd, Unset):
            rpd = UNSET
        else:
            rpd = self.rpd

        tpd: int | None | Unset
        if isinstance(self.tpd, Unset):
            tpd = UNSET
        else:
            tpd = self.tpd

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update({})
        if rpm is not UNSET:
            field_dict["rpm"] = rpm
        if rpm_burst is not UNSET:
            field_dict["rpm_burst"] = rpm_burst
        if rpd is not UNSET:
            field_dict["rpd"] = rpd
        if tpd is not UNSET:
            field_dict["tpd"] = tpd

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)

        def _parse_rpm(data: object) -> int | None | Unset:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(int | None | Unset, data)

        rpm = _parse_rpm(d.pop("rpm", UNSET))

        def _parse_rpm_burst(data: object) -> int | None | Unset:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(int | None | Unset, data)

        rpm_burst = _parse_rpm_burst(d.pop("rpm_burst", UNSET))

        def _parse_rpd(data: object) -> int | None | Unset:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(int | None | Unset, data)

        rpd = _parse_rpd(d.pop("rpd", UNSET))

        def _parse_tpd(data: object) -> int | None | Unset:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(int | None | Unset, data)

        tpd = _parse_tpd(d.pop("tpd", UNSET))

        vault_api_limits = cls(
            rpm=rpm,
            rpm_burst=rpm_burst,
            rpd=rpd,
            tpd=tpd,
        )

        vault_api_limits.additional_properties = d
        return vault_api_limits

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
