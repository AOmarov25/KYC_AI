from __future__ import annotations

import datetime
from collections.abc import Mapping
from typing import Any, TypeVar
from uuid import UUID

from attrs import define as _attrs_define
from attrs import field as _attrs_field
from dateutil.parser import isoparse

T = TypeVar("T", bound="RolledBackResponse")


@_attrs_define
class RolledBackResponse:
    """
    Attributes:
        note_id (UUID):
        rollback_from (int): Revision number whose body was restored onto the note.
        new_current_revision (int): Post-rollback revision counter (always > the previous one).
        updated_at (datetime.datetime):
    """

    note_id: UUID
    rollback_from: int
    new_current_revision: int
    updated_at: datetime.datetime
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        note_id = str(self.note_id)

        rollback_from = self.rollback_from

        new_current_revision = self.new_current_revision

        updated_at = self.updated_at.isoformat()

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "note_id": note_id,
                "rollback_from": rollback_from,
                "new_current_revision": new_current_revision,
                "updated_at": updated_at,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        note_id = UUID(d.pop("note_id"))

        rollback_from = d.pop("rollback_from")

        new_current_revision = d.pop("new_current_revision")

        updated_at = isoparse(d.pop("updated_at"))

        rolled_back_response = cls(
            note_id=note_id,
            rollback_from=rollback_from,
            new_current_revision=new_current_revision,
            updated_at=updated_at,
        )

        rolled_back_response.additional_properties = d
        return rolled_back_response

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
