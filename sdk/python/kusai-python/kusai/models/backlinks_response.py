from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, TypeVar
from uuid import UUID

from attrs import define as _attrs_define
from attrs import field as _attrs_field

if TYPE_CHECKING:
    from ..models.backlink_note import BacklinkNote


T = TypeVar("T", bound="BacklinksResponse")


@_attrs_define
class BacklinksResponse:
    """
    Attributes:
        note_id (UUID):
        backlinks (list[BacklinkNote]):
        total (int):
    """

    note_id: UUID
    backlinks: list[BacklinkNote]
    total: int
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        note_id = str(self.note_id)

        backlinks = []
        for backlinks_item_data in self.backlinks:
            backlinks_item = backlinks_item_data.to_dict()
            backlinks.append(backlinks_item)

        total = self.total

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "note_id": note_id,
                "backlinks": backlinks,
                "total": total,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.backlink_note import BacklinkNote

        d = dict(src_dict)
        note_id = UUID(d.pop("note_id"))

        backlinks = []
        _backlinks = d.pop("backlinks")
        for backlinks_item_data in _backlinks:
            backlinks_item = BacklinkNote.from_dict(backlinks_item_data)

            backlinks.append(backlinks_item)

        total = d.pop("total")

        backlinks_response = cls(
            note_id=note_id,
            backlinks=backlinks,
            total=total,
        )

        backlinks_response.additional_properties = d
        return backlinks_response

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
