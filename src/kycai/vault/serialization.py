"""Markdown + YAML-frontmatter serialization for vault notes (Phase 8A).

Each note is persisted on disk as::

    ---
    id: <uuid>
    title: <string>
    tags: [<string>, ...]
    created_at: <iso-8601>
    updated_at: <iso-8601>
    revision: <int>
    ---
    <body>

The frontmatter format mirrors ТЗ §4.1 exactly. We use pyyaml's `safe_*`
loaders so a tampered file can never trigger code execution.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import yaml


# Hard cap well above the highest tier limit (Enterprise = 1 MB). Any note
# at or past this cap is treated as malformed/malicious and rejected before
# yaml.safe_load gets a chance to run.
MAX_NOTE_SIZE_BYTES_HARD = 1024 * 1024  # 1 MB

# Delimiter lines for the frontmatter block. We require the file to start
# with `---\n` to be considered valid.
_FRONTMATTER_RE = re.compile(
    r"^---\s*\n(?P<meta>.*?\n)---\s*\n?(?P<body>.*)$",
    re.DOTALL,
)

# Bits we strip from user-supplied markdown before persistence per user spec §7.
_EMBED_RE = re.compile(r"!\[\[.*?\]\]")
_SCRIPT_RE = re.compile(r"<script.*?</script>", re.DOTALL | re.IGNORECASE)
_STYLE_RE = re.compile(r"<style.*?</style>", re.DOTALL | re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")


@dataclass
class NoteContent:
    """Parsed note — metadata plus body."""

    id: uuid.UUID
    title: str
    created_at: datetime
    updated_at: datetime
    revision: int
    body: str
    tags: list[str] = field(default_factory=list)

    def size_bytes(self) -> int:
        """Serialized size (bytes) including frontmatter."""
        return len(self.to_markdown().encode("utf-8"))

    def to_markdown(self) -> str:
        """Emit the `---\\n...\\n---\\n<body>` representation."""
        meta: dict[str, Any] = {
            "id": str(self.id),
            "title": self.title,
            "tags": list(self.tags),
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "revision": int(self.revision),
        }
        yaml_text = yaml.safe_dump(
            meta,
            sort_keys=False,
            allow_unicode=True,
            default_flow_style=False,
        )
        body = self.body if self.body.endswith("\n") else self.body + "\n"
        return f"---\n{yaml_text}---\n{body}" if self.body else f"---\n{yaml_text}---\n"

    @classmethod
    def from_markdown(cls, raw: str) -> "NoteContent":
        """Parse a note file. Raises ValueError on anything malformed."""
        if len(raw.encode("utf-8")) > MAX_NOTE_SIZE_BYTES_HARD:
            raise ValueError(
                f"Note exceeds hard size cap ({MAX_NOTE_SIZE_BYTES_HARD} bytes)"
            )

        match = _FRONTMATTER_RE.match(raw)
        if not match:
            raise ValueError("Invalid markdown frontmatter: missing `---` delimiters")

        try:
            meta = yaml.safe_load(match.group("meta"))
        except yaml.YAMLError as e:
            raise ValueError(f"Invalid markdown frontmatter: {e}") from e

        if not isinstance(meta, dict):
            raise ValueError("Invalid markdown frontmatter: metadata is not a mapping")

        body = match.group("body")

        try:
            note_id = uuid.UUID(str(meta["id"]))
        except KeyError as e:
            raise ValueError("Missing 'id' in frontmatter") from e
        except (ValueError, AttributeError) as e:
            raise ValueError(f"Invalid 'id' in frontmatter: {e}") from e

        title = str(meta.get("title") or "").strip()
        if not title:
            raise ValueError("Missing 'title' in frontmatter")

        tags_raw = meta.get("tags", [])
        if tags_raw is None:
            tags: list[str] = []
        elif isinstance(tags_raw, list):
            tags = [str(t) for t in tags_raw]
        else:
            raise ValueError("'tags' must be a list")

        try:
            revision = int(meta.get("revision", 1))
        except (TypeError, ValueError) as e:
            raise ValueError(f"Invalid 'revision' in frontmatter: {e}") from e

        try:
            created_at = _parse_dt(meta["created_at"])
            updated_at = _parse_dt(meta["updated_at"])
        except KeyError as e:
            raise ValueError(f"Missing timestamp in frontmatter: {e}") from e

        return cls(
            id=note_id,
            title=title,
            tags=tags,
            created_at=created_at,
            updated_at=updated_at,
            revision=revision,
            body=body,
        )


def _parse_dt(value: Any) -> datetime:
    """Parse a frontmatter timestamp. Accepts ISO-8601 strings and live datetimes."""
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value)
        except ValueError as e:
            raise ValueError(f"Invalid ISO timestamp: {value!r}") from e
    raise ValueError(f"Unsupported timestamp type: {type(value).__name__}")


def strip_unsafe_markdown(body: str) -> str:
    """Apply the Phase 8A markdown policy (user spec §7) to *body*.

    Stripped:
      * embeds `![[...]]`           — feature removed from MVP
      * `<script>...</script>`      — would be XSS if rendered elsewhere
      * `<style>...</style>`        — same rationale
      * any remaining HTML tags     — tag removed, text content retained

    Kept as-is:
      * headings / paragraphs / lists / code blocks / tables
      * inline `#tags`
      * wikilinks `[[note]]` as plain text (no graph resolution in 8A)
    """
    body = _EMBED_RE.sub("", body)
    body = _SCRIPT_RE.sub("", body)
    body = _STYLE_RE.sub("", body)
    body = _HTML_TAG_RE.sub("", body)
    return body
