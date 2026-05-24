"""Temporary scratch storage for ``/research`` (v2 deliverable).

Per spec §7: "при необходимости лишнее сбрасывает в vault или cloud
с пометкой temp ... после затирает temp vault и временные файлы".

Strategy:

* **Default** target is the user's vault — every paying tier has it,
  so this is the one place we can rely on.
* **Cloud** is used in addition for users who have it (enterprise /
  admin) AND when an individual source exceeds a higher threshold —
  because cloud writes are more expensive (network) than vault
  writes (local FS) and we don't want to pay for them on every
  small page.
* Each saved item carries the tag ``temp:research:<sid>`` (vault) or
  lives under ``/temp/research/<sid>/`` (cloud) so cleanup is a
  single tag query / folder delete.

The orchestrator decides when to invoke :func:`save_step_sources`
based on accumulated material size — see
``execute_plan._archive_step_if_needed``. The cleanup path runs
unconditionally at every session end (success / cancel / fail) and
is best-effort: a failure to clean a single item is logged and
swallowed, never blocking the user's report delivery.
"""

from __future__ import annotations

import re
from typing import Any

import structlog
from sqlalchemy import select

from kycai.cloud.nextcloud import (
    CloudError,
    CloudNotFound,
    CloudUnavailable,
)
from kycai.cloud.provisioning import get_user_client
from kycai.config.settings import get_settings
from kycai.db.models import UserNote
from kycai.profile.service import get_or_create_user

log = structlog.get_logger(__name__)


# Saving an individual fetched source to vault is cheap. Above 64 KB
# we additionally try cloud (if eligible) — vault stores body in
# Postgres + a markdown file, both fine with KB-scale content but
# unwieldy for full-page MB dumps.
SOURCE_CLOUD_THRESHOLD_BYTES: int = 64 * 1024


def temp_tag(session_id: str) -> str:
    """Vault tag we apply to every research-temp note."""
    return f"temp:research:{session_id}"


def cloud_temp_folder(session_id: str) -> str:
    """Cloud subpath we write research-temp files to."""
    return f"_temp/research/{session_id}"


# ── save side ──────────────────────────────────────────────────────────────


_TITLE_TRIM = re.compile(r"\s+")


def _slugify_title(title: str, fallback: str) -> str:
    cleaned = _TITLE_TRIM.sub(" ", (title or "").strip()) or fallback
    # Vault will slugify on its own; here we only trim to a sensible length.
    return cleaned[:80]


def _is_cloud_eligible(plan: str) -> bool:
    """Mirrored locally to avoid a circular import on
    ``cloud.provisioning`` from inside the orchestrator."""
    from kycai.cloud.provisioning import is_eligible

    return is_eligible(plan)


async def save_step_sources(
    *,
    session_factory: Any,
    tid: int,
    plan: str,
    session_id: str,
    step_idx: int,
    step_title: str,
    sources: list[dict[str, str]],
) -> dict[str, list[str]]:
    """Persist *sources* (each with ``url``, ``title``, ``content``)
    to the user's temp scratch.

    Returns a manifest ``{"vault": [<note_id_str>, ...],
    "cloud": [<path>, ...]}`` so the orchestrator can decide whether
    to swap inline content for references in the synthesis payload.
    Best-effort — individual save failures log and continue.
    """
    out: dict[str, list[str]] = {"vault": [], "cloud": []}
    if not sources:
        return out

    cloud_client = None
    cloud_ok = _is_cloud_eligible(plan)
    if cloud_ok:
        try:
            settings = get_settings()
            async with session_factory() as db:
                user_row = await get_or_create_user(db, tid)
                cloud_client = await get_user_client(
                    session=db, user=user_row, plan=plan, settings=settings,
                )
        except (CloudUnavailable, CloudError) as exc:
            log.info(
                "research.temp.cloud_unavailable",
                tid=tid, error=str(exc),
            )
            cloud_client = None
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "research.temp.cloud_init_failed",
                tid=tid, error=str(exc),
            )
            cloud_client = None

    # Vault ops use a fresh session per call (the repository commits).
    from kycai.config.settings import get_settings as _gs
    from kycai.vault.repository import VaultRepository

    workspace_root = _gs().workspace_root

    for s_idx, source in enumerate(sources, start=1):
        url = source.get("url") or ""
        title_in = source.get("title") or ""
        body = source.get("content") or ""
        if not body:
            continue

        size = len(body.encode("utf-8"))
        save_to_cloud = (
            cloud_client is not None and size >= SOURCE_CLOUD_THRESHOLD_BYTES
        )

        # Vault note title is human-readable so the user can browse
        # ``/note search temp`` and recognise what they fetched.
        note_title = _slugify_title(
            f"[research:{session_id[:8]}] step {step_idx} src {s_idx}: {title_in}",
            fallback=f"[research:{session_id[:8]}] step {step_idx} src {s_idx}",
        )
        note_body = (
            f"# {title_in}\n\n"
            f"Source: {url}\n\n"
            "---\n\n"
            f"{body[:60_000]}"   # Postgres body cap
        )

        try:
            async with session_factory() as db:
                user_row = await get_or_create_user(db, tid)
                repo = VaultRepository(db, workspace_root)
                note = await repo.create_note(
                    user_id=user_row.id,
                    telegram_id=tid,
                    title=note_title,
                    body=note_body,
                    tags=[
                        temp_tag(session_id),
                        f"step:{step_idx}",
                        "research-temp",
                    ],
                    plan=plan,
                    folder="_research_temp",
                )
                out["vault"].append(str(note.id))
                await db.commit()
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "research.temp.vault_save_failed",
                tid=tid, sid=session_id, step=step_idx,
                src=s_idx, error=str(exc),
            )

        if save_to_cloud and cloud_client is not None:
            cloud_path = (
                f"{cloud_temp_folder(session_id)}/"
                f"step{step_idx:02d}_src{s_idx:02d}_"
                f"{_slugify_title(title_in, 'source')[:32]}.md"
            )
            try:
                # Auto-create parent folders top-down.
                parts = cloud_path.split("/")
                cur = ""
                for seg in parts[:-1]:
                    cur = f"{cur}/{seg}" if cur else seg
                    try:
                        await cloud_client.mkdir(cur)
                    except CloudError:
                        pass
                await cloud_client.write(cloud_path, note_body.encode("utf-8"))
                out["cloud"].append(cloud_path)
            except CloudError as exc:
                log.warning(
                    "research.temp.cloud_save_failed",
                    tid=tid, sid=session_id, step=step_idx,
                    src=s_idx, error=str(exc),
                )

    log.info(
        "research.temp.saved",
        tid=tid, sid=session_id, step=step_idx,
        vault_count=len(out["vault"]),
        cloud_count=len(out["cloud"]),
    )
    return out


# ── cleanup side ───────────────────────────────────────────────────────────


async def cleanup_session(
    *,
    session_factory: Any,
    tid: int,
    plan: str,
    session_id: str,
) -> dict[str, int]:
    """Delete every temp artefact tied to *session_id*. Idempotent —
    a session that never wrote anything still gets a ``{vault: 0,
    cloud: 0}`` result; a partially-saved session gets cleaned to
    completion.

    Vault: hard-delete notes whose ``tags`` array contains
    ``temp_tag(session_id)``. Cloud: delete the
    ``_temp/research/<sid>/`` folder if it exists.
    """
    counts = {"vault": 0, "cloud": 0}
    tag = temp_tag(session_id)

    # Vault.
    try:
        async with session_factory() as db:
            user_row = await get_or_create_user(db, tid)
            stmt = select(UserNote.id).where(
                UserNote.user_id == user_row.id,
                UserNote.deleted_at.is_(None),
                UserNote.tags.contains([tag]),
            )
            result = await db.execute(stmt)
            note_ids = [str(nid) for nid in result.scalars().all()]
        if note_ids:
            from kycai.config.settings import get_settings as _gs

            from kycai.vault.repository import VaultRepository

            for nid in note_ids:
                try:
                    async with session_factory() as db:
                        user_row = await get_or_create_user(db, tid)
                        repo = VaultRepository(
                            db, _gs().workspace_root,
                        )
                        await repo.delete_note(
                            user_id=user_row.id,
                            telegram_id=tid,
                            identifier=nid,
                            hard=True,
                            plan=plan,
                        )
                        await db.commit()
                        counts["vault"] += 1
                except Exception as exc:  # noqa: BLE001
                    log.warning(
                        "research.temp.vault_delete_failed",
                        tid=tid, sid=session_id, note_id=nid,
                        error=str(exc),
                    )
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "research.temp.vault_cleanup_failed",
            tid=tid, sid=session_id, error=str(exc),
        )

    # Cloud.
    if _is_cloud_eligible(plan):
        try:
            settings = get_settings()
            async with session_factory() as db:
                user_row = await get_or_create_user(db, tid)
                client = await get_user_client(
                    session=db, user=user_row, plan=plan, settings=settings,
                )
            if client is not None:
                try:
                    await client.delete(cloud_temp_folder(session_id))
                    counts["cloud"] = 1
                except CloudNotFound:
                    pass   # nothing to clean — fine.
                except CloudError as exc:
                    log.warning(
                        "research.temp.cloud_delete_failed",
                        tid=tid, sid=session_id, error=str(exc),
                    )
        except (CloudUnavailable, CloudError) as exc:
            log.info(
                "research.temp.cloud_cleanup_skip",
                tid=tid, sid=session_id, error=str(exc),
            )

    log.info(
        "research.temp.cleaned",
        tid=tid, sid=session_id,
        vault_deleted=counts["vault"], cloud_deleted=counts["cloud"],
    )
    return counts


__all__ = [
    "SOURCE_CLOUD_THRESHOLD_BYTES",
    "cleanup_session",
    "cloud_temp_folder",
    "save_step_sources",
    "temp_tag",
]
