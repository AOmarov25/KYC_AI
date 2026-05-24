from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar, cast
from uuid import UUID

from attrs import define as _attrs_define
from attrs import field as _attrs_field

T = TypeVar("T", bound="BrokenLink")


@_attrs_define
class BrokenLink:
    """
    Attributes:
        id (UUID):
        source_note_id (UUID):
        target_slug (str):
        display_text (None | str):
    """

    id: UUID
    source_note_id: UUID
    target_slug: str
    display_text: None | str
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        id = str(self.id)

        source_note_id = str(self.source_note_id)

        target_slug = self.target_slug

        display_text: None | str
        display_text = self.display_text

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "id": id,
                "source_note_id": source_note_id,
                "target_slug": target_slug,
                "display_text": display_text,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        id = UUID(d.pop("id"))

        source_note_id = UUID(d.pop("source_note_id"))

        target_slug = d.pop("target_slug")

        def _parse_display_text(data: object) -> None | str:
            if data is None:
                return data
            return cast(None | str, data)

        display_text = _parse_display_text(d.pop("display_text"))

        broken_link = cls(
            id=id,
            source_note_id=source_note_id,
            target_slug=target_slug,
            display_text=display_text,
        )

        broken_link.additional_properties = d
        return broken_link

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
