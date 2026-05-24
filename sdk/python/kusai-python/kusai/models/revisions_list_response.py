from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, TypeVar
from uuid import UUID

from attrs import define as _attrs_define
from attrs import field as _attrs_field

if TYPE_CHECKING:
    from ..models.revision_summary import RevisionSummary


T = TypeVar("T", bound="RevisionsListResponse")


@_attrs_define
class RevisionsListResponse:
    """
    Attributes:
        note_id (UUID):
        current_revision (int):
        revisions (list[RevisionSummary]):
        total (int):
    """

    note_id: UUID
    current_revision: int
    revisions: list[RevisionSummary]
    total: int
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        note_id = str(self.note_id)

        current_revision = self.current_revision

        revisions = []
        for revisions_item_data in self.revisions:
            revisions_item = revisions_item_data.to_dict()
            revisions.append(revisions_item)

        total = self.total

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "note_id": note_id,
                "current_revision": current_revision,
                "revisions": revisions,
                "total": total,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.revision_summary import RevisionSummary

        d = dict(src_dict)
        note_id = UUID(d.pop("note_id"))

        current_revision = d.pop("current_revision")

        revisions = []
        _revisions = d.pop("revisions")
        for revisions_item_data in _revisions:
            revisions_item = RevisionSummary.from_dict(revisions_item_data)

            revisions.append(revisions_item)

        total = d.pop("total")

        revisions_list_response = cls(
            note_id=note_id,
            current_revision=current_revision,
            revisions=revisions,
            total=total,
        )

        revisions_list_response.additional_properties = d
        return revisions_list_response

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
