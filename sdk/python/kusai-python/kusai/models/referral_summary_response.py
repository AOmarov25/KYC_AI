from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar

from attrs import define as _attrs_define
from attrs import field as _attrs_field

T = TypeVar("T", bound="ReferralSummaryResponse")


@_attrs_define
class ReferralSummaryResponse:
    """
    Attributes:
        referral_code (str):
        referral_link (str):
        pending_count (int):
        qualified_count (int):
        reward_days_total (int):
    """

    referral_code: str
    referral_link: str
    pending_count: int
    qualified_count: int
    reward_days_total: int
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        referral_code = self.referral_code

        referral_link = self.referral_link

        pending_count = self.pending_count

        qualified_count = self.qualified_count

        reward_days_total = self.reward_days_total

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "referral_code": referral_code,
                "referral_link": referral_link,
                "pending_count": pending_count,
                "qualified_count": qualified_count,
                "reward_days_total": reward_days_total,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        referral_code = d.pop("referral_code")

        referral_link = d.pop("referral_link")

        pending_count = d.pop("pending_count")

        qualified_count = d.pop("qualified_count")

        reward_days_total = d.pop("reward_days_total")

        referral_summary_response = cls(
            referral_code=referral_code,
            referral_link=referral_link,
            pending_count=pending_count,
            qualified_count=qualified_count,
            reward_days_total=reward_days_total,
        )

        referral_summary_response.additional_properties = d
        return referral_summary_response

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
