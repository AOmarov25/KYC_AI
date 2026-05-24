from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar, cast
from uuid import UUID

from attrs import define as _attrs_define
from attrs import field as _attrs_field

T = TypeVar("T", bound="OutgoingLink")


@_attrs_define
class OutgoingLink:
    """
    Attributes:
        id (UUID):
        target_slug (str):
        target_note_id (None | UUID):
        display_text (None | str):
        is_broken (bool):
    """

    id: UUID
    target_slug: str
    target_note_id: None | UUID
    display_text: None | str
    is_broken: bool
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        id = str(self.id)

        target_slug = self.target_slug

        target_note_id: None | str
        if isinstance(self.target_note_id, UUID):
            target_note_id = str(self.target_note_id)
        else:
            target_note_id = self.target_note_id

        display_text: None | str
        display_text = self.display_text

        is_broken = self.is_broken

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "id": id,
                "target_slug": target_slug,
                "target_note_id": target_note_id,
                "display_text": display_text,
                "is_broken": is_broken,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        id = UUID(d.pop("id"))

        target_slug = d.pop("target_slug")

        def _parse_target_note_id(data: object) -> None | UUID:
            if data is None:
                return data
            try:
                if not isinstance(data, str):
                    raise TypeError()
                target_note_id_type_0 = UUID(data)

                return target_note_id_type_0
            except (TypeError, ValueError, AttributeError, KeyError):
                pass
            return cast(None | UUID, data)

        target_note_id = _parse_target_note_id(d.pop("target_note_id"))

        def _parse_display_text(data: object) -> None | str:
            if data is None:
                return data
            return cast(None | str, data)

        display_text = _parse_display_text(d.pop("display_text"))

        is_broken = d.pop("is_broken")

        outgoing_link = cls(
            id=id,
            target_slug=target_slug,
            target_note_id=target_note_id,
            display_text=display_text,
            is_broken=is_broken,
        )

        outgoing_link.additional_properties = d
        return outgoing_link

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
