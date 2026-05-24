"""Audit log writer + vault-source persistence for /onionKyc (Phase 27 C5).

Two responsibilities, kept in one module so the Telegram handler has
a single import surface:

1. ``record_call(...)`` — append one row to ``onion_call_log``,
   regardless of outcome. Wraps the SQLAlchemy session for the
   handler so we don't pollute the handler with ORM details.

2. ``persist_dive_to_vault(...)`` — store a successful /onionKyc_dive
   result as an immutable note in the user's vault under
   ``wiki-sources/`` (Karpathy LLM-Wiki raw layer). Returns the
   created note id so the handler can show a clickable reference.

Both helpers swallow their own DB errors and log them — the
darknet-OSINT pipeline must never fail because audit/vault writing
hit a transient DB issue.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import structlog

from kycai.config.settings import get_settings
from kycai.db.models import OnionCallLog
from kycai.onion.client import DiveResult, MapResult, SearchHit

log = structlog.get_logger(__name__)


# ── audit log ────────────────────────────────────────────────────────────────


async def record_call(
    session_factory: Any,
    *,
    user_id: uuid.UUID | None,
    telegram_id: int,
    action: str,                    # 'search' | 'dive' | 'map'
    query: str | None = None,
    url: str | None = None,
    is_onion_url: bool = False,
    hit_count: int | None = None,
    pages_crawled: int | None = None,
    duration_s: float | None = None,
    blocked_categories: list[str] | None = None,
    status: str = "success",        # 'success' | 'blocked' | 'error' | 'timeout'
    error: str | None = None,
) -> None:
    """Append one ``onion_call_log`` row. Never raises."""
    try:
        async with session_factory() as session:
            row = OnionCallLog(
                user_id=user_id,
                telegram_id=telegram_id,
                action=action,
                query=(query or "")[:2000] or None,
                url=(url or "")[:2000] or None,
                is_onion_url=is_onion_url,
                hit_count=hit_count,
                pages_crawled=pages_crawled,
                duration_s=duration_s,
                blocked_categories=list(blocked_categories or []),
                status=status,
                error=(error or "")[:500] or None,
            )
            session.add(row)
            await session.commit()
    except Exception as exc:  # noqa: BLE001 — never break the user flow
        log.warning(
            "onkyc.audit_write_failed",
            tid=telegram_id,
            action=action,
            error=str(exc),
        )


# ── vault persistence ───────────────────────────────────────────────────────


async def persist_dive_to_vault(
    session_factory: Any,
    *,
    user_id: uuid.UUID,
    telegram_id: int,
    plan: str,
    dive: DiveResult,
    blocked_categories: list[str],
) -> str | None:
    """Store a successful /onionKyc_dive into the user's vault.

    Lands under ``wiki-sources/`` as an immutable note (Karpathy
    raw layer). Returns the note's slug on success, ``None`` on
    failure (quota, feature disabled, or DB error). Errors are
    logged but never propagated — vault persistence is a *bonus*,
    not a blocker for the chat reply.
    """
    try:
        from kycai.vault.repository import VaultRepository
        from kycai.vault.wiki_layout import WIKI_SOURCES
    except Exception as exc:  # noqa: BLE001
        log.warning("onkyc.vault_import_failed", error=str(exc))
        return None

    title_base = (dive.title or dive.url).strip()[:150]
    title = f"[onionKyc] {title_base}"

    body = (
        f"# {title}\n\n"
        f"<!-- ingested {datetime.now(timezone.utc).date().isoformat()}"
        f" via /onionKyc_dive (Phase 27, raw layer) -->\n\n"
        f"**Source:** {dive.url}\n"
        f"**Fetched in:** {dive.duration_s}s · {dive.size_bytes} bytes\n"
    )
    if blocked_categories:
        body += f"**Redacted categories:** {', '.join(blocked_categories)}\n"
    body += "\n---\n\n"
    if dive.analysis:
        body += "## Analysis (kus-reasoning)\n\n"
        body += dive.analysis.strip() + "\n\n---\n\n"
    body += "## Raw content\n\n"
    body += (dive.content or "").strip()[:30_000]

    try:
        settings = get_settings()
        workspace_root = Path(settings.workspace_root)
        async with session_factory() as session:
            repo = VaultRepository(session, workspace_root)
            note = await repo.create_note(
                user_id=user_id,
                telegram_id=telegram_id,
                title=title,
                body=body,
                tags=["onion", "raw", "darknet"],
                plan=plan,
                folder=WIKI_SOURCES,
                is_immutable=True,
            )
        log.info(
            "onkyc.dive.vault_saved",
            tid=telegram_id,
            note_slug=note.slug,
            url=dive.url[:120],
        )
        return note.slug
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "onkyc.vault_write_failed",
            tid=telegram_id,
            url=dive.url[:120],
            error=str(exc),
        )
        return None


__all__ = ["record_call", "persist_dive_to_vault"]
