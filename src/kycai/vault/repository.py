"""Vault repository — CRUD with user isolation + optimistic locking (Phase 8A).

Every method that touches the DB MUST filter by `user_id`. There is no
"admin bypass" in this layer; cross-user access is simply not representable.

File and DB writes are coordinated as follows:
* create_note()  file FIRST, DB second; on DB failure the file is unlinked
* update_note()  file via temp + rename (atomic), DB commits after
* rename_note()  write new file, commit DB, then unlink old file
* delete_note()  DB soft-delete first; hard-delete removes the file

If a file write fails after the DB already committed, a background sweeper
will eventually reconcile (follow-up work). For Phase 8A the common path
is the atomic temp-rename which keeps either old or new content visible.
"""

from __future__ import annotations

import logging
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from kycai.config.plans import (
    get_vault_feature,
    get_vault_limit,
    get_vault_revisions_limit,
)
from kycai.db.models import NoteRevision, UserNote
from kycai.vault.indexer import (
    EmbeddingServiceError,
    delete_chunks_by_note,
    index_note,
    tombstone_chunks_by_note,
)
from kycai.vault.link_indexer import reindex_links
from kycai.vault.link_queries import rebuild_broken_links_on_create
from kycai.vault.revisions import (
    DEFAULT_HISTORY_LIMIT,
    get_revision,
    get_revision_history,
    prune_revisions,
    snapshot_revision,
)
from kycai.vault.metrics import (
    vault_link_reindex_seconds,
    vault_links_auto_resolved_total,
    vault_links_created_total,
    vault_note_conflict_total,
    vault_note_create_total,
    vault_note_delete_total,
    vault_note_rename_total,
    vault_note_tags_update_total,
    vault_note_update_total,
    vault_op_latency_seconds,
    vault_quota_exceeded_total,
    vault_rag_chunks_indexed_total,
    vault_rag_index_fail_total,
    vault_rag_index_latency_seconds,
    vault_revisions_created_total,
    vault_revisions_per_note,
    vault_revisions_pruned_total,
    vault_rollbacks_total,
    vault_search_total,
)
from kycai.vault.paths import safe_note_path, slugify, vault_path_for_user
from kycai.vault.serialization import NoteContent, strip_unsafe_markdown

logger = logging.getLogger(__name__)


# ── exceptions ────────────────────────────────────────────────────────────────


class VaultError(Exception):
    """Base class for vault repository errors."""


class NoteNotFound(VaultError):
    """Requested note does not exist, is soft-deleted, or belongs to someone else."""


class RevisionConflict(VaultError):
    """Optimistic-lock revision mismatch.

    Phase 8A returns this directly to the user ("reopen the note"); Phase 8C
    will consume it and render a 3-way diff UI.
    """

    def __init__(self, expected: int, actual: int, note_id: uuid.UUID):
        self.expected = expected
        self.actual = actual
        self.note_id = note_id
        super().__init__(f"Revision conflict: expected={expected}, actual={actual}")


class VaultQuotaExceeded(VaultError):
    """Plan tier limit exceeded (notes count, note size, or daily ops)."""

    def __init__(self, limit_type: str, current: int, maximum: int):
        self.limit_type = limit_type
        self.current = current
        self.maximum = maximum
        super().__init__(
            f"Vault quota exceeded: {limit_type} {current}/{maximum}"
        )


class VaultFeatureDisabled(VaultError):
    """Feature disabled for the caller's plan (e.g. RAG on free)."""


class RevisionNotFound(VaultError):
    """Requested revision does not exist or belongs to another user (Phase 10C).

    The cross-user case collapses into the same error as "missing" so
    the user doesn't learn whether a ``(note_id, rev_num)`` pair exists
    for a different account. Same opacity rule as ``NoteNotFound``.
    """


class NoteImmutable(VaultError):
    """Mutation attempted on an ``is_immutable=True`` note (Phase 26A).

    Raised by ``update_note`` / ``append_note`` / ``delete_note`` /
    ``move_note`` when the targeted row is a raw-source artefact (e.g.
    ingested via ``vault_ingest_url``). The Karpathy LLM-Wiki pattern
    keeps the raw layer immutable; the LLM should respond by creating
    or updating a wiki page that links back to the source instead.
    """

    def __init__(self, note_id, slug: str | None = None):
        self.note_id = note_id
        self.slug = slug
        super().__init__(
            f"Note {slug or note_id} is marked immutable — copy its content "
            "into a wiki-* folder note (e.g. wiki-sources) and link back "
            "via [[{slug}]] instead of editing the raw source."
        )


# ── repository ────────────────────────────────────────────────────────────────


class VaultRepository:
    """CRUD over user_notes with strict per-user isolation."""

    def __init__(self, session: AsyncSession, workspace_root: Path):
        self.session = session
        self.workspace_root = Path(workspace_root)

    # ── internal helpers ──────────────────────────────────────────────────────

    def _vault_dir(self, telegram_id: int) -> Path:
        return vault_path_for_user(self.workspace_root, telegram_id)

    async def _note_count(self, user_id: uuid.UUID) -> int:
        stmt = (
            select(func.count())
            .select_from(UserNote)
            .where(
                UserNote.user_id == user_id,
                UserNote.deleted_at.is_(None),
            )
        )
        return int((await self.session.execute(stmt)).scalar_one())

    def _require_crud(self, plan: str) -> None:
        if not get_vault_feature(plan, "crud"):
            raise VaultFeatureDisabled(f"Vault CRUD disabled for plan {plan}")

    async def _maybe_index(self, note: UserNote, body: str, plan: str) -> None:
        """Index *note* if the caller's plan has RAG; no-op on free.

        Runs inline (we await it) so callers can reason about state. If the
        embedding endpoint is unreachable or the batch fails, we log and
        swallow — the note was already committed, and the next update will
        retry indexing. A future background sweeper can backfill.

        Prometheus instrumentation:
        * ``kycai_vault_rag_index_latency_seconds`` per tier (full path)
        * ``kycai_vault_rag_chunks_indexed_total`` per tier (count)
        * ``kycai_vault_rag_index_fail_total`` per (tier, error_type)
        """
        if not get_vault_feature(plan, "rag"):
            return
        start = time.perf_counter()
        try:
            inserted = await index_note(self.session, note, body)
            vault_rag_chunks_indexed_total.labels(tier=plan).inc(inserted)
        except EmbeddingServiceError as e:
            logger.warning(
                "vault.index embedding failed note=%s: %s", note.id, e
            )
            await self.session.rollback()
            vault_rag_index_fail_total.labels(
                tier=plan, error_type="embedding"
            ).inc()
        except Exception as e:  # pragma: no cover - defensive
            logger.exception(
                "vault.index unexpected failure note=%s: %s", note.id, e
            )
            await self.session.rollback()
            vault_rag_index_fail_total.labels(
                tier=plan, error_type="other"
            ).inc()
        finally:
            vault_rag_index_latency_seconds.labels(tier=plan).observe(
                time.perf_counter() - start
            )

    async def _maybe_reindex_links(
        self, note: UserNote, body: str, plan: str
    ) -> None:
        """Rebuild outgoing wikilinks for *note*. Defensive — never raises.

        Runs after the note is already committed, so a failure here
        leaves the note intact and the next edit will retry. Kept
        separate from ``_maybe_index`` because RAG requires a tier
        feature flag; wikilinks are free for everyone (they're local
        graph structure, not compute-heavy).

        Emits `kycai_vault_link_reindex_seconds` (histogram) per
        tier and `kycai_vault_links_created_total{status}` per tier
        so dashboards can track resolved vs broken ratios without
        per-user cardinality.
        """
        start = time.perf_counter()
        try:
            summary = await reindex_links(self.session, note, body)
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning(
                "vault.links reindex failed note=%s: %s", note.id, exc
            )
            await self.session.rollback()
            return
        finally:
            vault_link_reindex_seconds.labels(tier=plan).observe(
                time.perf_counter() - start
            )
        if summary["resolved"]:
            vault_links_created_total.labels(
                tier=plan, status="resolved"
            ).inc(summary["resolved"])
        if summary["broken"]:
            vault_links_created_total.labels(
                tier=plan, status="broken"
            ).inc(summary["broken"])

    @staticmethod
    def _read_body_for_snapshot(file_path: Path) -> str | None:
        """Read the pre-update body from disk. Returns None on any failure.

        Used by :meth:`update_note` to capture the old content before
        ``_atomic_write`` replaces it. Snapshot is best-effort — a read
        failure must not prevent the edit itself.
        """
        try:
            raw = file_path.read_text(encoding="utf-8")
            return NoteContent.from_markdown(raw).body
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning(
                "vault.revisions snapshot read failed path=%s: %s",
                file_path,
                exc,
            )
            return None

    async def _maybe_prune_revisions(
        self, note_id: uuid.UUID, plan: str
    ) -> None:
        """Trim per-note revisions to the user's tier cap, best-effort.

        Runs AFTER the update commit: pruning keeps the table bounded
        by the tier ``revisions_limit`` (free=5, pro=50, zeroclaw=100,
        enterprise=-1). A prune failure must not void a successful
        update — the next edit will clean up the leftover row.
        """
        limit = get_vault_revisions_limit(plan)
        if limit <= 0:
            return
        try:
            pruned = await prune_revisions(self.session, note_id, limit)
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning(
                "vault.revisions prune failed note=%s: %s", note_id, exc
            )
            await self.session.rollback()
            return
        if pruned:
            vault_revisions_pruned_total.labels(tier=plan).inc(pruned)

    async def _maybe_resolve_broken_backlinks(
        self, note: UserNote, plan: str
    ) -> None:
        """Point previously-broken links at *note* if any match its slug.

        Completes the "I deleted foo, then created foo again" round
        trip: any surviving ``[[foo]]`` in other notes gets auto-wired
        to the new note id instead of staying broken forever.
        Defensive like the outgoing indexer — failures don't corrupt
        the create flow.
        """
        try:
            resolved = await rebuild_broken_links_on_create(self.session, note)
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning(
                "vault.links broken-link rebuild failed note=%s: %s",
                note.id,
                exc,
            )
            await self.session.rollback()
            return
        if resolved:
            vault_links_auto_resolved_total.labels(tier=plan).inc(resolved)

    @staticmethod
    def _raise_quota(plan: str, limit_type: str, current: int, maximum: int) -> None:
        """Emit metric + raise VaultQuotaExceeded in one place."""
        vault_quota_exceeded_total.labels(tier=plan, limit_type=limit_type).inc()
        raise VaultQuotaExceeded(limit_type, current, maximum)

    # ── read ──────────────────────────────────────────────────────────────────

    # Sentinel for list_notes folder filter — distinct from None (= inbox).
    _ALL_FOLDERS = object()

    async def list_notes(
        self,
        user_id: uuid.UUID,
        page: int = 1,
        page_size: int = 20,
        folder: str | None | object = _ALL_FOLDERS,
    ) -> tuple[list[UserNote], int]:
        """Paginated listing of a user's live (non-deleted) notes.

        ``folder`` semantics (Phase 10A):
          * default sentinel ``_ALL_FOLDERS`` → no folder filter (legacy
            behaviour — all notes regardless of folder).
          * ``None`` → only inbox (notes whose folder column is NULL).
          * any string → notes in that exact folder. Caller is
            responsible for normalising via ``normalize_folder`` first.

        Returns (notes, total_count).
        """
        start = time.perf_counter()
        try:
            if page < 1:
                page = 1
            if page_size < 1 or page_size > 100:
                page_size = 20

            base = select(UserNote).where(
                UserNote.user_id == user_id,
                UserNote.deleted_at.is_(None),
            )
            if folder is not self._ALL_FOLDERS:
                if folder is None:
                    base = base.where(UserNote.folder.is_(None))
                else:
                    base = base.where(UserNote.folder == folder)

            total = int(
                (
                    await self.session.execute(
                        select(func.count()).select_from(base.subquery())
                    )
                ).scalar_one()
            )

            result = await self.session.execute(
                base.order_by(UserNote.updated_at.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
            notes = list(result.scalars().all())
            return notes, total
        finally:
            vault_op_latency_seconds.labels(op="list").observe(
                time.perf_counter() - start
            )

    async def get_note_by_slug_or_id(
        self,
        user_id: uuid.UUID,
        identifier: str,
    ) -> UserNote:
        """Fetch a live note by slug or UUID. Enforces user_id isolation."""
        try:
            note_id = uuid.UUID(identifier)
            stmt = select(UserNote).where(
                UserNote.id == note_id,
                UserNote.user_id == user_id,
                UserNote.deleted_at.is_(None),
            )
        except ValueError:
            stmt = select(UserNote).where(
                UserNote.slug == identifier,
                UserNote.user_id == user_id,
                UserNote.deleted_at.is_(None),
            )

        note = (await self.session.execute(stmt)).scalar_one_or_none()
        if note is None:
            raise NoteNotFound(f"Note {identifier!r} not found for user")
        return note

    async def read_note_file(
        self,
        user_id: uuid.UUID,
        telegram_id: int,
        identifier: str,
    ) -> tuple[UserNote, NoteContent]:
        """Fetch note metadata and parse its file contents."""
        note = await self.get_note_by_slug_or_id(user_id, identifier)
        file_path = safe_note_path(self._vault_dir(telegram_id), note.slug)
        content = NoteContent.from_markdown(file_path.read_text(encoding="utf-8"))
        return note, content

    # ── write ─────────────────────────────────────────────────────────────────

    async def create_note(
        self,
        user_id: uuid.UUID,
        telegram_id: int,
        title: str,
        body: str,
        tags: list[str] | None,
        plan: str,
        folder: str | None = None,
        is_immutable: bool = False,
    ) -> UserNote:
        """Create a new note. Enforces tier feature + limits.

        ``folder`` (Phase 10A) is normalised by the caller via
        ``kycai.vault.folders.normalize_folder``; passing the raw user
        string here would skip validation. The repository stores
        whatever it is given.

        ``is_immutable`` (Phase 26A) marks the note as a raw-source
        artefact the LLM is forbidden from mutating — see ``update_note``,
        ``append_note``, ``delete_note``, ``move_note`` for the guard.
        Set true by ``vault_ingest_url`` so freshly ingested article
        bodies can't be accidentally rewritten.

        File is written first; if the DB insert fails (e.g. slug collision
        the caller did not pre-empt) the file is cleaned up.
        """
        start = time.perf_counter()
        self._require_crud(plan)

        max_notes = get_vault_limit(plan, "max_notes")
        if max_notes != -1:
            current = await self._note_count(user_id)
            if current >= max_notes:
                self._raise_quota(plan, "max_notes", current, max_notes)

        body_clean = strip_unsafe_markdown(body)
        size_bytes = len(body_clean.encode("utf-8"))
        max_size_bytes = get_vault_limit(plan, "max_note_size_kb") * 1024
        if max_size_bytes > 0 and size_bytes > max_size_bytes:
            self._raise_quota(plan, "note_size_bytes", size_bytes, max_size_bytes)

        slug = slugify(title)
        vault_dir = self._vault_dir(telegram_id)
        file_path = safe_note_path(vault_dir, slug)

        note_id = uuid.uuid4()
        if file_path.exists():
            # Slug collision on disk (rare — DB unique index normally catches
            # this first). Append short id hex so the two coexist.
            slug = f"{slug}-{note_id.hex[:6]}"[:160]
            file_path = safe_note_path(vault_dir, slug)

        now = datetime.now(timezone.utc)
        content = NoteContent(
            id=note_id,
            title=title,
            tags=list(tags or []),
            created_at=now,
            updated_at=now,
            revision=1,
            body=body_clean,
        )
        _atomic_write(file_path, content.to_markdown())

        note = UserNote(
            id=note_id,
            user_id=user_id,
            slug=slug,
            title=title,
            tags=list(tags or []),
            path=f"{slug}.md",
            revision=1,
            size_bytes=size_bytes,
            created_at=now,
            updated_at=now,
            folder=folder,
            is_immutable=bool(is_immutable),
        )
        self.session.add(note)
        try:
            await self.session.commit()
        except IntegrityError:
            await self.session.rollback()
            file_path.unlink(missing_ok=True)
            raise
        except Exception:
            await self.session.rollback()
            file_path.unlink(missing_ok=True)
            raise

        await self.session.refresh(note)
        vault_note_create_total.labels(tier=plan).inc()
        vault_op_latency_seconds.labels(op="create").observe(
            time.perf_counter() - start
        )
        await self._maybe_index(note, body_clean, plan)
        await self._maybe_reindex_links(note, body_clean, plan)
        await self._maybe_resolve_broken_backlinks(note, plan)
        return note

    async def update_note(
        self,
        user_id: uuid.UUID,
        telegram_id: int,
        identifier: str,
        new_body: str,
        expected_revision: int,
        plan: str,
    ) -> UserNote:
        """Replace the body of an existing note under optimistic locking."""
        start = time.perf_counter()
        self._require_crud(plan)

        note = await self.get_note_by_slug_or_id(user_id, identifier)
        if getattr(note, "is_immutable", False):
            raise NoteImmutable(note.id, note.slug)
        if note.revision != expected_revision:
            vault_note_conflict_total.labels(tier=plan).inc()
            raise RevisionConflict(expected_revision, note.revision, note.id)

        body_clean = strip_unsafe_markdown(new_body)
        size_bytes = len(body_clean.encode("utf-8"))
        max_size_bytes = get_vault_limit(plan, "max_note_size_kb") * 1024
        if max_size_bytes > 0 and size_bytes > max_size_bytes:
            self._raise_quota(plan, "note_size_bytes", size_bytes, max_size_bytes)

        now = datetime.now(timezone.utc)
        new_revision = note.revision + 1
        note_id = note.id

        file_path = safe_note_path(self._vault_dir(telegram_id), note.slug)
        # Read pre-update body for the revision snapshot BEFORE the atomic
        # write overwrites the file. Any failure here (missing file,
        # corrupted frontmatter) is swallowed: we'd rather ship the update
        # without a snapshot than refuse a legitimate edit.
        old_body = self._read_body_for_snapshot(file_path)

        content = NoteContent(
            id=note.id,
            title=note.title,
            tags=list(note.tags),
            created_at=note.created_at,
            updated_at=now,
            revision=new_revision,
            body=body_clean,
        )
        _atomic_write(file_path, content.to_markdown())

        # Stage the pre-update snapshot on the same session so it commits
        # atomically with the user_notes update below. Phase 10C.
        if old_body is not None:
            snapshot_revision(self.session, note, old_body)
            vault_revisions_created_total.labels(tier=plan).inc()

        note.revision = new_revision
        note.size_bytes = size_bytes
        note.updated_at = now
        await self.session.commit()
        await self.session.refresh(note)
        vault_note_update_total.labels(tier=plan).inc()
        vault_op_latency_seconds.labels(op="update").observe(
            time.perf_counter() - start
        )
        await self._maybe_index(note, body_clean, plan)
        await self._maybe_reindex_links(note, body_clean, plan)
        await self._maybe_prune_revisions(note_id, plan)
        return note

    async def delete_note(
        self,
        user_id: uuid.UUID,
        telegram_id: int,
        identifier: str,
        hard: bool = False,
        plan: str = "unknown",
    ) -> None:
        """Soft delete (default) or hard delete. Returns None on success.

        *plan* is used only to label the Prometheus counter — the call itself
        does not gate on tier (if a user no longer has vault-crud we still
        want them to be able to remove old notes).
        """
        start = time.perf_counter()
        note = await self.get_note_by_slug_or_id(user_id, identifier)
        if getattr(note, "is_immutable", False):
            raise NoteImmutable(note.id, note.slug)
        note_id = note.id
        note.deleted_at = datetime.now(timezone.utc)
        await self.session.commit()
        if hard:
            file_path = safe_note_path(self._vault_dir(telegram_id), note.slug)
            file_path.unlink(missing_ok=True)
            # FK cascade will wipe note_chunks once the user is deleted,
            # but the note row itself stays soft-deleted — wipe chunks
            # directly so search doesn't need to filter tombstones.
            try:
                await delete_chunks_by_note(self.session, note_id)
            except Exception as e:  # pragma: no cover - defensive
                logger.exception("vault.delete chunks wipe failed: %s", e)
        else:
            # Soft-delete: tombstone chunks so search ignores them while
            # keeping them around for a grace window.
            try:
                await tombstone_chunks_by_note(self.session, note_id)
            except Exception as e:  # pragma: no cover - defensive
                logger.exception("vault.delete chunks tombstone failed: %s", e)
        vault_note_delete_total.labels(tier=plan).inc()
        vault_op_latency_seconds.labels(op="delete").observe(
            time.perf_counter() - start
        )

    async def rename_note(
        self,
        user_id: uuid.UUID,
        telegram_id: int,
        identifier: str,
        new_title: str,
        plan: str,
    ) -> UserNote:
        """Rename a note: updates title and slug, moves file if slug changes."""
        start = time.perf_counter()
        self._require_crud(plan)

        note = await self.get_note_by_slug_or_id(user_id, identifier)
        new_slug = slugify(new_title)

        now = datetime.now(timezone.utc)
        vault_dir = self._vault_dir(telegram_id)

        if new_slug == note.slug:
            # Title textually changed but slug is identical (e.g. casing): only
            # the DB + file frontmatter update.
            file_path = safe_note_path(vault_dir, note.slug)
            content = NoteContent.from_markdown(file_path.read_text(encoding="utf-8"))
            content.title = new_title
            content.updated_at = now
            content.revision += 1
            _atomic_write(file_path, content.to_markdown())

            note.title = new_title
            note.revision = content.revision
            note.updated_at = now
            await self.session.commit()
            await self.session.refresh(note)
            vault_note_rename_total.labels(tier=plan).inc()
            vault_op_latency_seconds.labels(op="rename").observe(
                time.perf_counter() - start
            )
            return note

        # Slug changes — resolve any collision first, then move.
        target_slug = new_slug
        new_path = safe_note_path(vault_dir, target_slug)
        if new_path.exists():
            target_slug = f"{new_slug}-{note.id.hex[:6]}"[:160]
            new_path = safe_note_path(vault_dir, target_slug)

        old_path = safe_note_path(vault_dir, note.slug)
        content = NoteContent.from_markdown(old_path.read_text(encoding="utf-8"))
        content.title = new_title
        content.updated_at = now
        content.revision += 1
        _atomic_write(new_path, content.to_markdown())

        note.title = new_title
        note.slug = target_slug
        note.path = f"{target_slug}.md"
        note.revision = content.revision
        note.updated_at = now
        await self.session.commit()
        await self.session.refresh(note)

        # Unlink the old file *after* DB commit so a crash in between leaves
        # both files around (recoverable) rather than zero files (data loss).
        old_path.unlink(missing_ok=True)
        vault_note_rename_total.labels(tier=plan).inc()
        vault_op_latency_seconds.labels(op="rename").observe(
            time.perf_counter() - start
        )
        return note

    async def set_tags(
        self,
        user_id: uuid.UUID,
        telegram_id: int,
        identifier: str,
        tags: list[str],
        plan: str,
    ) -> UserNote:
        """Replace the tag list on a note. Persists to DB + frontmatter."""
        start = time.perf_counter()
        self._require_crud(plan)

        note = await self.get_note_by_slug_or_id(user_id, identifier)
        now = datetime.now(timezone.utc)

        file_path = safe_note_path(self._vault_dir(telegram_id), note.slug)
        content = NoteContent.from_markdown(file_path.read_text(encoding="utf-8"))
        content.tags = list(tags)
        content.updated_at = now
        content.revision += 1
        _atomic_write(file_path, content.to_markdown())

        note.tags = list(tags)
        note.revision = content.revision
        note.updated_at = now
        await self.session.commit()
        await self.session.refresh(note)
        vault_note_tags_update_total.labels(tier=plan).inc()
        vault_op_latency_seconds.labels(op="set_tags").observe(
            time.perf_counter() - start
        )
        return note

    async def move_to_folder(
        self,
        user_id: uuid.UUID,
        identifier: str,
        new_folder: str | None,
    ) -> UserNote:
        """Move a note to a different folder (Phase 10A).

        ``new_folder`` must already be normalised by the caller via
        :func:`kycai.vault.folders.normalize_folder` — pass ``None`` for
        inbox. The on-disk file is **not** moved (folders are flat
        metadata, not nested directories), only the DB row + updated_at.
        """
        start = time.perf_counter()
        note = await self.get_note_by_slug_or_id(user_id, identifier)
        if getattr(note, "is_immutable", False):
            raise NoteImmutable(note.id, note.slug)
        note.folder = new_folder
        note.updated_at = datetime.now(timezone.utc)
        await self.session.commit()
        await self.session.refresh(note)
        vault_op_latency_seconds.labels(op="move_to_folder").observe(
            time.perf_counter() - start
        )
        return note

    # ── revision history (Phase 10C) ──────────────────────────────────────────

    async def list_revisions(
        self,
        user_id: uuid.UUID,
        identifier: str,
        limit: int = DEFAULT_HISTORY_LIMIT,
    ) -> tuple[UserNote, list[NoteRevision]]:
        """Return the note + its revision history, newest-first.

        Both lookups are user-scoped: ``get_note_by_slug_or_id`` filters
        on ``user_id`` for the note itself, and ``get_revision_history``
        re-applies the same filter on the revision rows. The double
        filter is intentional — belt-and-braces so a bug in either
        layer cannot leak another user's history.
        """
        note = await self.get_note_by_slug_or_id(user_id, identifier)
        revs = await get_revision_history(
            self.session, user_id, note.id, limit=limit
        )
        return note, revs

    async def get_revision_snapshot(
        self,
        user_id: uuid.UUID,
        identifier: str,
        revision_num: int,
    ) -> tuple[UserNote, NoteRevision]:
        """Fetch a specific past revision. Raises ``RevisionNotFound``.

        The note is resolved first (so a cross-user ``identifier`` 404s
        the same as an unknown note), then the revision row is pulled
        with the same user_id filter.
        """
        note = await self.get_note_by_slug_or_id(user_id, identifier)
        rev = await get_revision(self.session, user_id, note.id, revision_num)
        if rev is None:
            raise RevisionNotFound(
                f"Revision {revision_num} not found for note {note.id}"
            )
        return note, rev

    async def rollback_to_revision(
        self,
        user_id: uuid.UUID,
        telegram_id: int,
        identifier: str,
        revision_num: int,
        plan: str,
    ) -> UserNote:
        """Restore *revision_num*'s body onto the note (Phase 10C).

        Implemented on top of :meth:`update_note` so every invariant
        that guards a normal edit — optimistic lock, pre-update
        snapshot, RAG reindex, wikilink reindex, tier-bounded prune —
        applies here unchanged. Net effect:

        * The pre-rollback body becomes the newest snapshot (so a later
          "rollback to just before this rollback" is possible).
        * The note body is replaced with revision *revision_num*'s body.
        * Intermediate revisions are NOT deleted — time-travel stays
          possible in both directions until pruning evicts them.

        Raises ``RevisionNotFound`` on a missing or cross-user revision,
        mirroring ``get_revision_snapshot``.
        """
        note, rev = await self.get_revision_snapshot(
            user_id, identifier, revision_num
        )
        # Observe how deep the user's history is at rollback time so
        # dashboards can spot power-user patterns and the
        # RevisionsExplosion alert has data.
        _, all_revs = await self.list_revisions(
            user_id, str(note.id), limit=1000
        )
        vault_revisions_per_note.labels(tier=plan).observe(len(all_revs))
        result = await self.update_note(
            user_id=user_id,
            telegram_id=telegram_id,
            identifier=str(note.id),
            new_body=rev.body,
            expected_revision=note.revision,
            plan=plan,
        )
        vault_rollbacks_total.labels(tier=plan).inc()
        return result

    # ── search ────────────────────────────────────────────────────────────────

    async def search_keyword(
        self,
        user_id: uuid.UUID,
        telegram_id: int,
        query: str,
        limit: int = 10,
        plan: str = "unknown",
    ) -> list[tuple[UserNote, str]]:
        """MVP keyword search: ILIKE over title, snippet from file body.

        Phase 8B will replace this with hybrid BM25 + pgvector.
        """
        start = time.perf_counter()
        if not query.strip():
            return []
        if limit < 1:
            limit = 1
        if limit > 50:
            limit = 50

        stmt = (
            select(UserNote)
            .where(
                UserNote.user_id == user_id,
                UserNote.deleted_at.is_(None),
                UserNote.title.ilike(f"%{query}%"),
            )
            .order_by(UserNote.updated_at.desc())
            .limit(limit)
        )
        rows = list((await self.session.execute(stmt)).scalars().all())

        vault_dir = self._vault_dir(telegram_id)
        results: list[tuple[UserNote, str]] = []
        for note in rows:
            try:
                file_path = safe_note_path(vault_dir, note.slug)
                content = NoteContent.from_markdown(
                    file_path.read_text(encoding="utf-8")
                )
                snippet = content.body[:200]
                if len(content.body) > 200:
                    snippet = snippet + "..."
                results.append((note, snippet))
            except Exception as e:  # pragma: no cover - best-effort snippet
                logger.warning("vault.search snippet failed id=%s: %s", note.id, e)
                results.append((note, ""))
        vault_search_total.labels(tier=plan).inc()
        vault_op_latency_seconds.labels(op="search").observe(
            time.perf_counter() - start
        )
        return results


# ── helpers ────────────────────────────────────────────────────────────────────


def _atomic_write(path: Path, content: str) -> None:
    """Write *content* to *path* atomically via temp + os.replace().

    The temp file lives in the same directory so the rename is a pure
    filesystem move (no cross-device fallback).
    """
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(content, encoding="utf-8")
    tmp_path.replace(path)


__all__: list[str] = [
    "NoteImmutable",
    "NoteNotFound",
    "RevisionConflict",
    "RevisionNotFound",
    "VaultError",
    "VaultFeatureDisabled",
    "VaultQuotaExceeded",
    "VaultRepository",
]
