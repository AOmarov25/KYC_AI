from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, TypeVar
from uuid import UUID

from attrs import define as _attrs_define
from attrs import field as _attrs_field

if TYPE_CHECKING:
    from ..models.outgoing_link import OutgoingLink


T = TypeVar("T", bound="OutgoingResponse")


@_attrs_define
class OutgoingResponse:
    """
    Attributes:
        note_id (UUID):
        outgoing (list[OutgoingLink]):
        total (int):
    """

    note_id: UUID
    outgoing: list[OutgoingLink]
    total: int
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        note_id = str(self.note_id)

        outgoing = []
        for outgoing_item_data in self.outgoing:
            outgoing_item = outgoing_item_data.to_dict()
            outgoing.append(outgoing_item)

        total = self.total

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "note_id": note_id,
                "outgoing": outgoing,
                "total": total,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.outgoing_link import OutgoingLink

        d = dict(src_dict)
        note_id = UUID(d.pop("note_id"))

        outgoing = []
        _outgoing = d.pop("outgoing")
        for outgoing_item_data in _outgoing:
            outgoing_item = OutgoingLink.from_dict(outgoing_item_data)

            outgoing.append(outgoing_item)

        total = d.pop("total")

        outgoing_response = cls(
            note_id=note_id,
            outgoing=outgoing,
            total=total,
        )

        outgoing_response.additional_properties = d
        return outgoing_response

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
