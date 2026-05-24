from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar

from attrs import define as _attrs_define
from attrs import field as _attrs_field

T = TypeVar("T", bound="FolderInfo")


@_attrs_define
class FolderInfo:
    """One folder bucket.

    ``name`` is the concrete folder string or the literal ``"inbox"``
    sentinel (matching Phase 10A's ``display_folder`` convention) so
    response consumers don't have to special-case ``null``. The raw
    repo column is still ``NULL`` for inbox; the name here is purely a
    response-layer convenience.

        Attributes:
            name (str):
            is_inbox (bool):
            notes_count (int):
    """

    name: str
    is_inbox: bool
    notes_count: int
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        name = self.name

        is_inbox = self.is_inbox

        notes_count = self.notes_count

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "name": name,
                "is_inbox": is_inbox,
                "notes_count": notes_count,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        name = d.pop("name")

        is_inbox = d.pop("is_inbox")

        notes_count = d.pop("notes_count")

        folder_info = cls(
            name=name,
            is_inbox=is_inbox,
            notes_count=notes_count,
        )

        folder_info.additional_properties = d
        return folder_info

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
