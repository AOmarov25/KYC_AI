"""Stable memory transfer format (v1): export/import + validation."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from kycai.db.models import UserProfile, UserSettings
from kycai.vault.repository import VaultRepository

MEMORY_SCHEMA_VERSION = 1


@dataclass
class ImportSummary:
    schema_version: int
    total_notes: int
    created: int
    updated: int
    errors: list[str]
    dry_run: bool
    rolled_back: bool


async def build_memory_dump(
    session: AsyncSession,
    repo: VaultRepository,
    *,
    user_id,
    telegram_id: int,
) -> dict[str, Any]:
    prof = await session.scalar(sa.select(UserProfile).where(UserProfile.user_id == user_id))
    st = await session.scalar(sa.select(UserSettings).where(UserSettings.user_id == user_id))
    notes, _ = await repo.list_notes(user_id, page=1, page_size=10_000)
    notes_dump: list[dict[str, Any]] = []
    for n in notes:
        _, content = await repo.read_note_file(user_id, n.slug)
        notes_dump.append(
            {
                "slug": n.slug,
                "title": n.title,
                "folder": n.folder,
                "tags": list(n.tags or []),
                "body": content.body,
                "revision": n.revision,
                "updated_at": n.updated_at.isoformat() if n.updated_at else None,
            }
        )
    return {
        "schema_version": MEMORY_SCHEMA_VERSION,
        "exported_at": datetime.now(UTC).isoformat(),
        "user": {"telegram_id": telegram_id},
        "profile": (
            {
                "display_name": prof.display_name,
                "birth_date": prof.birth_date.isoformat() if prof.birth_date else None,
                "timezone": prof.timezone,
                "language": prof.language,
                "goals": prof.goals,
                "preferences": prof.preferences,
                "notes": prof.notes,
            }
            if prof
            else None
        ),
        "settings": (
            {
                "model_preference": str(st.model_preference),
                "rag_enabled": bool(st.rag_enabled),
                "voice_enabled": bool(st.voice_enabled),
            }
            if st
            else None
        ),
        "vault_notes": notes_dump,
    }


def validate_memory_dump(payload: dict[str, Any]) -> tuple[bool, str]:
    ver = int(payload.get("schema_version", 0) or 0)
    if ver != MEMORY_SCHEMA_VERSION:
        return False, f"unsupported schema_version={ver}, expected={MEMORY_SCHEMA_VERSION}"
    if not isinstance(payload.get("vault_notes"), list):
        return False, "vault_notes must be a list"
    return True, "ok"

