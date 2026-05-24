from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar, cast
from uuid import UUID

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

T = TypeVar("T", bound="SearchItem")


@_attrs_define
class SearchItem:
    """
    Attributes:
        note_id (UUID):
        slug (str):
        title (str):
        snippet (str):
        score (float):
        semantic_rank (int | None | Unset):
        lexical_rank (int | None | Unset):
        heading_path (list[str] | Unset):
    """

    note_id: UUID
    slug: str
    title: str
    snippet: str
    score: float
    semantic_rank: int | None | Unset = UNSET
    lexical_rank: int | None | Unset = UNSET
    heading_path: list[str] | Unset = UNSET
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        note_id = str(self.note_id)

        slug = self.slug

        title = self.title

        snippet = self.snippet

        score = self.score

        semantic_rank: int | None | Unset
        if isinstance(self.semantic_rank, Unset):
            semantic_rank = UNSET
        else:
            semantic_rank = self.semantic_rank

        lexical_rank: int | None | Unset
        if isinstance(self.lexical_rank, Unset):
            lexical_rank = UNSET
        else:
            lexical_rank = self.lexical_rank

        heading_path: list[str] | Unset = UNSET
        if not isinstance(self.heading_path, Unset):
            heading_path = self.heading_path

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "note_id": note_id,
                "slug": slug,
                "title": title,
                "snippet": snippet,
                "score": score,
            }
        )
        if semantic_rank is not UNSET:
            field_dict["semantic_rank"] = semantic_rank
        if lexical_rank is not UNSET:
            field_dict["lexical_rank"] = lexical_rank
        if heading_path is not UNSET:
            field_dict["heading_path"] = heading_path

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        note_id = UUID(d.pop("note_id"))

        slug = d.pop("slug")

        title = d.pop("title")

        snippet = d.pop("snippet")

        score = d.pop("score")

        def _parse_semantic_rank(data: object) -> int | None | Unset:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(int | None | Unset, data)

        semantic_rank = _parse_semantic_rank(d.pop("semantic_rank", UNSET))

        def _parse_lexical_rank(data: object) -> int | None | Unset:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(int | None | Unset, data)

        lexical_rank = _parse_lexical_rank(d.pop("lexical_rank", UNSET))

        heading_path = cast(list[str], d.pop("heading_path", UNSET))

        search_item = cls(
            note_id=note_id,
            slug=slug,
            title=title,
            snippet=snippet,
            score=score,
            semantic_rank=semantic_rank,
            lexical_rank=lexical_rank,
            heading_path=heading_path,
        )

        search_item.additional_properties = d
        return search_item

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
