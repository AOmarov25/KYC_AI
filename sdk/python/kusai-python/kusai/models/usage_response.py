from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, TypeVar
from uuid import UUID

from attrs import define as _attrs_define
from attrs import field as _attrs_field

if TYPE_CHECKING:
    from ..models.vault_api_limits import VaultApiLimits
    from ..models.vault_api_usage import VaultApiUsage


T = TypeVar("T", bound="UsageResponse")


@_attrs_define
class UsageResponse:
    """
    Attributes:
        user_id (UUID):
        plan (str):
        vault_api_limits (VaultApiLimits): Explicit limit payload (``None`` on every field for enterprise).
        current_usage (VaultApiUsage): Current-window counters: rpm (this minute), rpd (today), tpd (today).
    """

    user_id: UUID
    plan: str
    vault_api_limits: VaultApiLimits
    current_usage: VaultApiUsage
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        user_id = str(self.user_id)

        plan = self.plan

        vault_api_limits = self.vault_api_limits.to_dict()

        current_usage = self.current_usage.to_dict()

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "user_id": user_id,
                "plan": plan,
                "vault_api_limits": vault_api_limits,
                "current_usage": current_usage,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.vault_api_limits import VaultApiLimits
        from ..models.vault_api_usage import VaultApiUsage

        d = dict(src_dict)
        user_id = UUID(d.pop("user_id"))

        plan = d.pop("plan")

        vault_api_limits = VaultApiLimits.from_dict(d.pop("vault_api_limits"))

        current_usage = VaultApiUsage.from_dict(d.pop("current_usage"))

        usage_response = cls(
            user_id=user_id,
            plan=plan,
            vault_api_limits=vault_api_limits,
            current_usage=current_usage,
        )

        usage_response.additional_properties = d
        return usage_response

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
