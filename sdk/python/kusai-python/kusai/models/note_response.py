from __future__ import annotations

import datetime
from collections.abc import Mapping
from typing import Any, TypeVar, cast
from uuid import UUID

from attrs import define as _attrs_define
from attrs import field as _attrs_field
from dateutil.parser import isoparse

T = TypeVar("T", bound="NoteResponse")


@_attrs_define
class NoteResponse:
    """
    Attributes:
        id (UUID):
        slug (str):
        title (str):
        body (str):
        tags (list[str]):
        folder (None | str):
        revision (int):
        created_at (datetime.datetime):
        updated_at (datetime.datetime):
        size_bytes (int):
    """

    id: UUID
    slug: str
    title: str
    body: str
    tags: list[str]
    folder: None | str
    revision: int
    created_at: datetime.datetime
    updated_at: datetime.datetime
    size_bytes: int
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        id = str(self.id)

        slug = self.slug

        title = self.title

        body = self.body

        tags = self.tags

        folder: None | str
        folder = self.folder

        revision = self.revision

        created_at = self.created_at.isoformat()

        updated_at = self.updated_at.isoformat()

        size_bytes = self.size_bytes

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "id": id,
                "slug": slug,
                "title": title,
                "body": body,
                "tags": tags,
                "folder": folder,
                "revision": revision,
                "created_at": created_at,
                "updated_at": updated_at,
                "size_bytes": size_bytes,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        id = UUID(d.pop("id"))

        slug = d.pop("slug")

        title = d.pop("title")

        body = d.pop("body")

        tags = cast(list[str], d.pop("tags"))

        def _parse_folder(data: object) -> None | str:
            if data is None:
                return data
            return cast(None | str, data)

        folder = _parse_folder(d.pop("folder"))

        revision = d.pop("revision")

        created_at = isoparse(d.pop("created_at"))

        updated_at = isoparse(d.pop("updated_at"))

        size_bytes = d.pop("size_bytes")

        note_response = cls(
            id=id,
            slug=slug,
            title=title,
            body=body,
            tags=tags,
            folder=folder,
            revision=revision,
            created_at=created_at,
            updated_at=updated_at,
            size_bytes=size_bytes,
        )

        note_response.additional_properties = d
        return note_response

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
