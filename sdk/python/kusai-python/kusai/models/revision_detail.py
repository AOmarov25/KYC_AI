from __future__ import annotations

import datetime
from collections.abc import Mapping
from typing import Any, TypeVar, cast
from uuid import UUID

from attrs import define as _attrs_define
from attrs import field as _attrs_field
from dateutil.parser import isoparse

T = TypeVar("T", bound="RevisionDetail")


@_attrs_define
class RevisionDetail:
    """
    Attributes:
        id (UUID):
        note_id (UUID):
        revision_num (int):
        title (str):
        body (str):
        tags (list[str]):
        folder (None | str):
        size_bytes (int):
        created_at (datetime.datetime):
    """

    id: UUID
    note_id: UUID
    revision_num: int
    title: str
    body: str
    tags: list[str]
    folder: None | str
    size_bytes: int
    created_at: datetime.datetime
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        id = str(self.id)

        note_id = str(self.note_id)

        revision_num = self.revision_num

        title = self.title

        body = self.body

        tags = self.tags

        folder: None | str
        folder = self.folder

        size_bytes = self.size_bytes

        created_at = self.created_at.isoformat()

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "id": id,
                "note_id": note_id,
                "revision_num": revision_num,
                "title": title,
                "body": body,
                "tags": tags,
                "folder": folder,
                "size_bytes": size_bytes,
                "created_at": created_at,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        id = UUID(d.pop("id"))

        note_id = UUID(d.pop("note_id"))

        revision_num = d.pop("revision_num")

        title = d.pop("title")

        body = d.pop("body")

        tags = cast(list[str], d.pop("tags"))

        def _parse_folder(data: object) -> None | str:
            if data is None:
                return data
            return cast(None | str, data)

        folder = _parse_folder(d.pop("folder"))

        size_bytes = d.pop("size_bytes")

        created_at = isoparse(d.pop("created_at"))

        revision_detail = cls(
            id=id,
            note_id=note_id,
            revision_num=revision_num,
            title=title,
            body=body,
            tags=tags,
            folder=folder,
            size_bytes=size_bytes,
            created_at=created_at,
        )

        revision_detail.additional_properties = d
        return revision_detail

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
