from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, TypeVar, cast
from uuid import UUID

from attrs import define as _attrs_define
from attrs import field as _attrs_field

if TYPE_CHECKING:
    from ..models.vault_api_limits import VaultApiLimits


T = TypeVar("T", bound="MeResponse")


@_attrs_define
class MeResponse:
    """
    Attributes:
        user_id (UUID):
        telegram_id (int | None):
        plan (str):
        auth_method (str):
        vault_api_limits (VaultApiLimits): Explicit limit payload (``None`` on every field for enterprise).
    """

    user_id: UUID
    telegram_id: int | None
    plan: str
    auth_method: str
    vault_api_limits: VaultApiLimits
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        user_id = str(self.user_id)

        telegram_id: int | None
        telegram_id = self.telegram_id

        plan = self.plan

        auth_method = self.auth_method

        vault_api_limits = self.vault_api_limits.to_dict()

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "user_id": user_id,
                "telegram_id": telegram_id,
                "plan": plan,
                "auth_method": auth_method,
                "vault_api_limits": vault_api_limits,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.vault_api_limits import VaultApiLimits

        d = dict(src_dict)
        user_id = UUID(d.pop("user_id"))

        def _parse_telegram_id(data: object) -> int | None:
            if data is None:
                return data
            return cast(int | None, data)

        telegram_id = _parse_telegram_id(d.pop("telegram_id"))

        plan = d.pop("plan")

        auth_method = d.pop("auth_method")

        vault_api_limits = VaultApiLimits.from_dict(d.pop("vault_api_limits"))

        me_response = cls(
            user_id=user_id,
            telegram_id=telegram_id,
            plan=plan,
            auth_method=auth_method,
            vault_api_limits=vault_api_limits,
        )

        me_response.additional_properties = d
        return me_response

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
