"""Vault tool executor — Phase 8C.

Validates LLM-issued tool calls against the plan ACL and argument schema,
then dispatches to :class:`kycai.vault.repository.VaultRepository`. Returns
JSON-safe result dicts that the agent loop feeds back to the model as
``role="tool"`` messages.
"""
from __future__ import annotations

import logging
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from kycai.config.plans import get_vault_feature
from kycai.vault.merge import three_way_merge
from kycai.vault.metrics import vault_note_conflict_resolved_total
from kycai.vault.paths import safe_note_path, vault_path_for_user
from kycai.vault.repository import (
    NoteImmutable,
    NoteNotFound,
    RevisionConflict,
    VaultFeatureDisabled,
    VaultQuotaExceeded,
    VaultRepository,
)
from kycai.vault.search import hybrid_search
from kycai.vault.serialization import NoteContent
from kycai.vault.tools import TOOL_ACL

logger = logging.getLogger(__name__)


class ToolExecutionError(Exception):
    """Structured tool-execution failure surfaced back to the LLM."""

    def __init__(self, code: str, message: str, details: dict | None = None):
        self.code = code
        self.message = message
        self.details = dict(details or {})
        super().__init__(message)


@dataclass
class _DeleteToken:
    note_id: uuid.UUID
    issued_at: datetime


# In-process store for delete confirmation tokens. TTL is short; entries
# are purged lazily on each read/write. A future phase may back this by
# Redis so the bot can scale horizontally.
_DELETE_TOKENS: dict[str, _DeleteToken] = {}
_TOKEN_TTL_SECONDS = 300


def _cleanup_tokens() -> None:
    now = datetime.now(timezone.utc)
    expired = [
        k
        for k, v in _DELETE_TOKENS.items()
        if (now - v.issued_at).total_seconds() > _TOKEN_TTL_SECONDS
    ]
    for k in expired:
        del _DELETE_TOKENS[k]


def _issue_delete_token(note_id: uuid.UUID) -> str:
    _cleanup_tokens()
    token = secrets.token_urlsafe(16)
    _DELETE_TOKENS[token] = _DeleteToken(
        note_id=note_id, issued_at=datetime.now(timezone.utc)
    )
    return token


def _consume_delete_token(token: str, note_id: uuid.UUID) -> bool:
    _cleanup_tokens()
    entry = _DELETE_TOKENS.get(token)
    if entry is None:
        return False
    if entry.note_id != note_id:
        return False
    del _DELETE_TOKENS[token]
    return True


class VaultToolExecutor:
    """Execute LLM-issued vault tool calls for a single user/session."""

    def __init__(
        self,
        session: AsyncSession,
        workspace_root: Path,
        user_id: uuid.UUID,
        telegram_id: int,
        plan: str,
    ):
        self.session = session
        self.workspace_root = Path(workspace_root)
        self.repo = VaultRepository(session, self.workspace_root)
        self.user_id = user_id
        self.telegram_id = telegram_id
        self.plan = plan

    def _check_acl(self, tool_name: str) -> None:
        if tool_name not in TOOL_ACL:
            raise ToolExecutionError(
                "unknown_tool", f"Tool {tool_name} is not recognised."
            )
        required = TOOL_ACL[tool_name]
        missing = [f for f in required if not get_vault_feature(self.plan, f)]
        if missing:
            raise ToolExecutionError(
                "tier_forbidden",
                f"Tool {tool_name} requires {missing} not available on plan "
                f"{self.plan!r}.",
                {"required_features": missing, "plan": self.plan},
            )

    async def execute(
        self,
        tool_name: str,
        arguments: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """Dispatch a tool call. Always returns a JSON-safe dict.

        ACL and quota errors propagate as :class:`ToolExecutionError` so the
        caller can surface a structured ``error`` message. Revision conflicts
        return a regular dict with ``status == "conflict"`` — Phase 8C's 3-way
        merge handler will augment this in commit 5.
        """
        self._check_acl(tool_name)
        args: dict[str, Any] = dict(arguments or {})

        handlers = {
            "vault_list_notes": self._list_notes,
            "vault_get_note": self._get_note,
            "vault_create_note": self._create_note,
            "vault_update_note": self._update_note,
            "vault_append_note": self._append_note,
            "vault_delete_note": self._delete_note,
            "vault_search": self._search,
            "vault_move_note": self._move_note,
            "vault_list_backlinks": self._list_backlinks,
            "vault_find_broken_links": self._find_broken_links,
            "vault_get_revision_history": self._get_revision_history,
            "vault_rollback_revision": self._rollback_revision,
            "vault_ingest_url": self._ingest_url,
        }
        handler = handlers[tool_name]

        try:
            return await handler(**args)
        except ToolExecutionError:
            raise
        except NoteNotFound as e:
            raise ToolExecutionError("not_found", str(e)) from e
        except NoteImmutable as e:
            # Phase 26A — explicit "this is a raw source, don't edit"
            # signal so the LLM knows to create a wiki page instead of
            # retrying the mutation. Returned as a regular dict so the
            # agent loop sees it as a normal tool result and can route
            # the follow-up turn.
            return {
                "status": "immutable_source",
                "note_id": str(e.note_id),
                "slug": e.slug,
                "hint": (
                    "This note is an immutable raw source (e.g. ingested "
                    "via vault_ingest_url). Don't try to edit it. Instead, "
                    "summarise / synthesise its content into a wiki page "
                    "via vault_create_note(folder=\"wiki-sources\" | "
                    "\"wiki-entities\" | \"wiki-concepts\" | \"wiki-synthesis\") "
                    f"and link back via [[{e.slug}]]."
                ),
            }
        except RevisionConflict as e:
            return {
                "status": "conflict",
                "note_id": str(e.note_id),
                "expected_revision": e.expected,
                "actual_revision": e.actual,
                "hint": (
                    "Call vault_get_note for the latest content, then retry "
                    "with the correct revision."
                ),
            }
        except VaultQuotaExceeded as e:
            raise ToolExecutionError(
                "quota_exceeded",
                str(e),
                {
                    "limit_type": e.limit_type,
                    "current": e.current,
                    "maximum": e.maximum,
                },
            ) from e
        except VaultFeatureDisabled as e:
            raise ToolExecutionError("feature_disabled", str(e)) from e
        except TypeError as e:
            # Bad LLM-supplied argument schema (missing or unknown kwarg)
            raise ToolExecutionError(
                "invalid_arguments", f"Invalid tool arguments: {e}"
            ) from e
        except Exception as e:  # pragma: no cover - defensive
            logger.exception("vault tool %s failed: %s", tool_name, e)
            raise ToolExecutionError("internal_error", str(e)) from e

    # ── handlers ──────────────────────────────────────────────────────────────

    async def _list_notes(
        self,
        limit: int = 20,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        limit = max(1, min(50, int(limit)))
        page = int(cursor) if cursor and str(cursor).isdigit() else 1
        notes, total = await self.repo.list_notes(
            self.user_id, page=page, page_size=limit
        )
        # 2026-04-26 — return a pre-rendered emoji-list block matching
        # /note list (cloud_commands.py format). The chat model
        # consistently ignored format hints in the description and
        # rendered a markdown table with UUIDs; surfacing the canonical
        # output as ``formatted_text`` lets the model paste it
        # verbatim instead.
        if total == 0:
            formatted_text = "📭 У тебя нет заметок."
        else:
            by_folder: dict[str | None, list[Any]] = {}
            for n in notes:
                by_folder.setdefault(getattr(n, "folder", None), []).append(n)
            lines = [f"📂 Заметок: {total} — стр. {page}"]
            for folder in sorted(by_folder, key=lambda f: (f is None, f or "")):
                bucket = by_folder[folder]
                label = folder if folder else "(root)"
                lines.append(f"\n📁 {label} ({len(bucket)})")
                for n in bucket:
                    tags = list(n.tags)
                    tag_str = f" [{', '.join(tags)}]" if tags else ""
                    lines.append(f"  • {n.title}{tag_str}  /{n.slug}")
            formatted_text = "\n".join(lines)

        return {
            "total": total,
            "page": page,
            "page_size": limit,
            "formatted_text": formatted_text,
            "notes": [
                {
                    "id": str(n.id),
                    "slug": n.slug,
                    "title": n.title,
                    "folder": getattr(n, "folder", None),
                    "tags": list(n.tags),
                    "revision": n.revision,
                    "updated_at": n.updated_at.isoformat(),
                }
                for n in notes
            ],
            "next_cursor": (
                str(page + 1) if len(notes) == limit else None
            ),
        }

    async def _get_note(self, note_id: str) -> dict[str, Any]:
        note, content = await self.repo.read_note_file(
            self.user_id, self.telegram_id, note_id
        )
        return {
            "id": str(note.id),
            "slug": note.slug,
            "title": note.title,
            "tags": list(note.tags),
            "body": content.body,
            "revision": note.revision,
            "updated_at": note.updated_at.isoformat(),
        }

    async def _create_note(
        self,
        title: str,
        body: str,
        tags: list[str] | None = None,
        folder: str | None = None,
        is_immutable: bool = False,
    ) -> dict[str, Any]:
        # Normalise folder if the LLM passed one. ``inbox`` and the
        # empty string both fall back to NULL so the existing
        # convention (NULL == inbox) keeps working without splitting
        # the count.
        from kycai.vault.folders import (
            INBOX_LABEL,
            FolderError,
            normalize_folder,
        )

        target_folder: str | None
        if folder is None or str(folder).strip() == "" or str(folder).strip().lower() == INBOX_LABEL:
            target_folder = None
        else:
            try:
                target_folder = normalize_folder(str(folder))
            except FolderError as e:
                raise ToolExecutionError("bad_folder", str(e)) from e

        note = await self.repo.create_note(
            user_id=self.user_id,
            telegram_id=self.telegram_id,
            title=str(title),
            body=str(body),
            tags=list(tags or []),
            plan=self.plan,
            folder=target_folder,
            is_immutable=bool(is_immutable),
        )
        return {
            "status": "created",
            "id": str(note.id),
            "slug": note.slug,
            "title": note.title,
            "revision": note.revision,
            "folder": target_folder or INBOX_LABEL,
            "is_immutable": bool(is_immutable),
        }

    async def _update_note(
        self,
        note_id: str,
        body: str,
        expected_revision: int,
    ) -> dict[str, Any]:
        # Happy path — no conflict → straight update.
        existing = await self.repo.get_note_by_slug_or_id(
            self.user_id, str(note_id)
        )
        if existing.revision == int(expected_revision):
            note = await self.repo.update_note(
                user_id=self.user_id,
                telegram_id=self.telegram_id,
                identifier=str(note_id),
                new_body=str(body),
                expected_revision=int(expected_revision),
                plan=self.plan,
            )
            return {
                "status": "updated",
                "id": str(note.id),
                "slug": note.slug,
                "revision": note.revision,
            }

        # Conflict path. Phase 8 does not persist revision history, so we
        # cannot reconstruct a true merge base. The conservative policy:
        # * if the user's body exactly matches current → treat as no-op
        #   (they agree, nothing to merge)
        # * otherwise → return a structured conflict with diff data; the
        #   Telegram layer will show the user the 3-button UI.
        #
        # True 3-way merge across divergent edits is Phase 9 work.
        _, current_content = await self.repo.read_note_file(
            self.user_id, self.telegram_id, str(note_id)
        )
        if str(body) == current_content.body:
            vault_note_conflict_resolved_total.labels(
                resolution="auto_merge"
            ).inc()
            return {
                "status": "merged",
                "id": str(existing.id),
                "slug": existing.slug,
                "revision": existing.revision,
                "note": (
                    "No effective change — your version matches the current "
                    "stored note."
                ),
            }

        # Run the 3-way merge purely to count conflict hunks for reporting;
        # we do not apply the merged content in MVP (safety-first).
        merge_result = three_way_merge(
            base=current_content.body,
            user_version=str(body),
            current_version=current_content.body,
        )
        return {
            "status": "conflict",
            "note_id": str(existing.id),
            "slug": existing.slug,
            "expected_revision": int(expected_revision),
            "actual_revision": existing.revision,
            "user_body": str(body),
            "current_body": current_content.body,
            "conflict_hunks_count": len(merge_result.conflict_hunks),
        }

    async def _append_note(
        self,
        note_id: str,
        text: str,
        expected_revision: int,
    ) -> dict[str, Any]:
        note, content = await self.repo.read_note_file(
            self.user_id, self.telegram_id, str(note_id)
        )
        if note.revision != int(expected_revision):
            raise RevisionConflict(
                int(expected_revision), note.revision, note.id
            )
        new_body = content.body + "\n\n" + str(text)
        updated = await self.repo.update_note(
            user_id=self.user_id,
            telegram_id=self.telegram_id,
            identifier=str(note_id),
            new_body=new_body,
            expected_revision=int(expected_revision),
            plan=self.plan,
        )
        return {
            "status": "appended",
            "id": str(updated.id),
            "slug": updated.slug,
            "revision": updated.revision,
        }

    async def _delete_note(
        self,
        note_id: str,
        confirm_token: str = "",
    ) -> dict[str, Any]:
        # 2026-04-26 — collapsed to one-shot deletion. The two-phase
        # confirm_token flow caused chronic delete hallucinations:
        # the model would issue the first call, receive the token,
        # tell the user «удалена», and never make the second call.
        # In a Telegram-LLM context the user's «удали X» message is
        # itself the confirmation, so a second LLM round-trip adds
        # no safety, only failure modes.
        # The ``confirm_token`` parameter is retained for backward
        # compatibility (callers that still pass one are simply
        # ignored — the note still gets deleted in one call).
        note = await self.repo.get_note_by_slug_or_id(
            self.user_id, str(note_id)
        )
        if confirm_token:
            # Best-effort consume — if it's stale, that's fine; we're
            # going to delete anyway. Keeps the token registry tidy.
            _consume_delete_token(str(confirm_token), note.id)

        await self.repo.delete_note(
            user_id=self.user_id,
            telegram_id=self.telegram_id,
            identifier=str(note_id),
            hard=False,
            plan=self.plan,
        )
        return {
            "ok": True,
            "status": "deleted",
            "id": str(note.id),
            "title": note.title,
        }

    async def _search(
        self,
        query: str,
        top_k: int = 5,
    ) -> dict[str, Any]:
        top_k = max(1, min(10, int(top_k)))
        results = await hybrid_search(
            session=self.session,
            user_id=self.user_id,
            query=str(query),
            top_k=top_k,
            tier=self.plan,
        )
        return {
            "query": query,
            "count": len(results),
            "results": [
                {
                    "note_id": str(r.note_id),
                    "title": r.note_title,
                    "slug": r.note_slug,
                    "tags": list(r.note_tags),
                    "heading_path": list(r.heading_path),
                    "snippet": r.chunk_content[:300],
                    "score": round(float(r.score), 3),
                }
                for r in results
            ],
        }

    async def _move_note(
        self,
        note_id: str,
        folder: str,
    ) -> dict[str, Any]:
        """Move a note to a different flat folder (Phase 10A).

        ``folder`` of "inbox" or empty string moves back to NULL. Other
        values are validated by :func:`normalize_folder`; invalid
        characters raise a ToolExecutionError with code ``bad_folder``.
        """
        from kycai.vault.folders import (
            INBOX_LABEL,
            FolderError,
            display_folder,
            normalize_folder,
        )

        if folder is None or folder.strip() == "" or folder.strip().lower() == INBOX_LABEL:
            target: str | None = None
        else:
            try:
                target = normalize_folder(folder)
            except FolderError as e:
                raise ToolExecutionError("bad_folder", str(e)) from e

        try:
            note = await self.repo.move_to_folder(
                user_id=self.user_id,
                identifier=note_id,
                new_folder=target,
            )
        except NoteNotFound as e:
            raise ToolExecutionError("not_found", str(e)) from e

        # Phase 10A — folder metric fires per tier at the caller layer
        # (repository doesn't know the plan label).
        from kycai.vault.metrics import vault_note_move_total

        vault_note_move_total.labels(tier=self.plan).inc()

        return {
            "status": "moved",
            "id": str(note.id),
            "slug": note.slug,
            "folder": display_folder(note.folder),
        }

    # ── Phase 10B — wikilinks tools ───────────────────────────────────────────

    async def _list_backlinks(self, note_id: str) -> dict[str, Any]:
        """Return notes that link to *note_id* via ``[[wikilinks]]``.

        User-scoping is enforced by :func:`get_note_by_slug_or_id` (only
        finds notes owned by ``self.user_id``) and by
        :func:`get_backlinks` which filters on ``user_id``.
        """
        from kycai.vault.link_queries import get_backlinks

        try:
            note = await self.repo.get_note_by_slug_or_id(
                self.user_id, note_id
            )
        except NoteNotFound as e:
            raise ToolExecutionError("not_found", str(e)) from e

        backlinks = await get_backlinks(
            self.repo.session, user_id=self.user_id, note_id=note.id
        )

        return {
            "status": "ok",
            "target_id": str(note.id),
            "target_slug": note.slug,
            "count": len(backlinks),
            "backlinks": [
                {
                    "id": str(src.id),
                    "slug": src.slug,
                    "title": src.title,
                    "updated_at": src.updated_at.isoformat(),
                }
                for src in backlinks
            ],
        }

    async def _find_broken_links(self, limit: int = 20) -> dict[str, Any]:
        """Return outgoing links in the user's vault that don't resolve.

        Scoped to ``self.user_id`` in :func:`get_broken_links`. Each
        item surfaces the source note's title so the LLM can explain
        what the user needs to fix.
        """
        from kycai.db.models import UserNote
        from kycai.vault.link_queries import get_broken_links
        from sqlalchemy import select

        cap = max(1, min(50, int(limit)))
        rows = await get_broken_links(
            self.repo.session, user_id=self.user_id, limit=cap
        )

        # Resolve source titles in one query.
        source_ids = {r.source_note_id for r in rows}
        source_lookup: dict[Any, tuple[str, str]] = {}
        if source_ids:
            stmt = select(UserNote.id, UserNote.title, UserNote.slug).where(
                UserNote.id.in_(source_ids),
                UserNote.user_id == self.user_id,
            )
            for row in (await self.repo.session.execute(stmt)).all():
                source_lookup[row.id] = (row.title, row.slug)

        items = []
        for link in rows:
            title, slug = source_lookup.get(
                link.source_note_id, ("(unknown)", "")
            )
            items.append(
                {
                    "source_id": str(link.source_note_id),
                    "source_slug": slug,
                    "source_title": title,
                    "target_slug": link.target_slug,
                    "display_text": link.display_text,
                }
            )

        return {
            "status": "ok",
            "count": len(items),
            "broken_links": items,
        }

    # ── revision history (Phase 10C) ──────────────────────────────────────────

    async def _get_revision_history(
        self, note_id: str, limit: int = 20
    ) -> dict[str, Any]:
        """Return recent revisions for *note_id*, newest-first.

        User-scoping is double-enforced: ``list_revisions`` in the
        repository filters on ``user_id`` when resolving the note AND
        when querying ``note_revisions``.
        """
        cap = max(1, min(50, int(limit)))
        try:
            note, revs = await self.repo.list_revisions(
                self.user_id, note_id, limit=cap
            )
        except NoteNotFound as e:
            raise ToolExecutionError("not_found", str(e)) from e

        return {
            "status": "ok",
            "note_id": str(note.id),
            "note_slug": note.slug,
            "current_revision": note.revision,
            "count": len(revs),
            "revisions": [
                {
                    "revision_num": r.revision_num,
                    "created_at": r.created_at.isoformat(),
                    "size_bytes": r.size_bytes,
                    "title": r.title,
                }
                for r in revs
            ],
        }

    async def _rollback_revision(
        self, note_id: str, revision_num: int
    ) -> dict[str, Any]:
        """Restore a past revision onto the note.

        Routes through :meth:`VaultRepository.rollback_to_revision`
        which in turn reuses ``update_note`` — giving us the same
        optimistic-lock + pre-rollback snapshot + tier-bounded prune
        semantics an ordinary edit has. Cross-user attempts collapse
        to ``not_found`` because both the note lookup and the revision
        lookup filter on ``self.user_id``.
        """
        from kycai.vault.repository import RevisionNotFound

        try:
            rev_num = int(revision_num)
        except (TypeError, ValueError) as e:
            raise ToolExecutionError(
                "invalid_argument",
                f"revision_num must be an integer, got {revision_num!r}",
            ) from e

        try:
            updated = await self.repo.rollback_to_revision(
                user_id=self.user_id,
                telegram_id=self.telegram_id,
                identifier=str(note_id),
                revision_num=rev_num,
                plan=self.plan,
            )
        except NoteNotFound as e:
            raise ToolExecutionError("not_found", str(e)) from e
        except RevisionNotFound as e:
            raise ToolExecutionError("not_found", str(e)) from e

        return {
            "status": "rolled_back",
            "id": str(updated.id),
            "slug": updated.slug,
            "restored_revision": rev_num,
            "new_revision": updated.revision,
        }

    # ── Phase 26B — Karpathy LLM-Wiki ingest pipeline ─────────────────────────

    async def _ingest_url(
        self,
        url: str,
        title_hint: str | None = None,
    ) -> dict[str, Any]:
        """Fetch *url* and persist it as an immutable raw source in inbox.

        Returns a structured result with the captured slug + a snippet
        + a strong follow-up nudge so the LLM creates wiki pages on
        the next iteration. The note itself is created with
        ``is_immutable=True`` so subsequent ``vault_update_note`` /
        ``vault_append_note`` / ``vault_delete_note`` / ``vault_move_note``
        attempts on the same slug are refused by the repository — the
        LLM must instead synthesise the content into ``wiki-*`` pages
        with backlinks via ``[[<slug>]]``.
        """
        from urllib.parse import urlparse

        from kycai.tools.search import web_fetch

        url = str(url or "").strip()
        if not url:
            raise ToolExecutionError(
                "invalid_argument", "url is required and must be non-empty"
            )
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            raise ToolExecutionError(
                "invalid_argument",
                f"Only http:// and https:// URLs are accepted, got {url!r}",
            )

        # Tier-1/2/3 fetch — same cascade as the regular ``web_fetch``
        # tool. SSRF gate happens inside ``web_fetch``. 100 KB cap is
        # fine: the body is then fed back into LLM context for
        # synthesis, and bigger sources just get truncated naturally.
        # robots.txt still checked (fail-open + no Redis cache here —
        # VaultAgentContext doesn't carry a redis handle, so we just
        # re-fetch robots.txt for each ingest. Acceptable: ingests are
        # rare relative to the regular ``web_fetch`` tool, and the
        # 5s robots.txt timeout caps the cost.
        try:
            body = await web_fetch(url, max_chars=100_000, timeout=30.0, redis=None)
        except Exception as exc:  # noqa: BLE001
            raise ToolExecutionError(
                "fetch_failed",
                f"Could not fetch {url}: {exc}",
            ) from exc

        body = (body or "").strip()
        if not body:
            raise ToolExecutionError(
                "fetch_empty",
                f"{url} returned no extractable text. Try a different "
                f"URL or paste the content directly.",
            )

        # Title resolution: explicit hint > first H1 in markdown >
        # host + path. Capped at 200 chars.
        if title_hint and str(title_hint).strip():
            title = str(title_hint).strip()[:200]
        else:
            first_h1 = ""
            for line in body.splitlines():
                stripped = line.strip()
                if stripped.startswith("# "):
                    first_h1 = stripped[2:].strip()
                    break
            if first_h1:
                title = first_h1[:200]
            else:
                host = parsed.netloc or "source"
                path_tail = (parsed.path or "/").rstrip("/").split("/")[-1] or "index"
                title = f"{host} — {path_tail}"[:200]

        # Header lets the user (and the LLM on follow-up turns) tell
        # the raw source from the wiki page at a glance.
        body_with_header = (
            f"# {title}\n\n"
            f"<!-- ingested 2026-04-27 from {url} (Karpathy LLM-Wiki raw layer) -->\n\n"
            f"**Source:** {url}\n\n"
            f"---\n\n"
            f"{body}"
        )

        from kycai.vault.wiki_layout import INBOX

        try:
            note = await self.repo.create_note(
                user_id=self.user_id,
                telegram_id=self.telegram_id,
                title=title,
                body=body_with_header,
                tags=["raw", "ingest", parsed.netloc],
                plan=self.plan,
                folder=INBOX,
                is_immutable=True,
            )
        except VaultQuotaExceeded as e:
            raise ToolExecutionError(
                "quota_exceeded",
                str(e),
                {
                    "limit_type": e.limit_type,
                    "current": e.current,
                    "maximum": e.maximum,
                },
            ) from e
        except VaultFeatureDisabled as e:
            raise ToolExecutionError("feature_disabled", str(e)) from e

        # Snippet for the LLM follow-up — long enough to drive
        # synthesis but short enough to keep the per-tool-result
        # budget reasonable. The full body is in the note on disk;
        # the LLM can call ``vault_get_note(<slug>)`` if it needs more.
        snippet = body[:3000]

        return {
            "status": "ingested",
            "id": str(note.id),
            "slug": note.slug,
            "title": note.title,
            "url": url,
            "host": parsed.netloc,
            "byte_count": note.size_bytes,
            "snippet": snippet,
            "next_step": (
                "Synthesise the captured content into wiki pages NOW. "
                "Mandatory: call vault_create_note(folder='wiki-sources', "
                f"title='{title}', body=<2-5 paragraph summary that "
                f"links back via [[{note.slug}]]>). "
                "Recommended: extract any unique people / orgs / products "
                "into wiki-entities pages, ideas / definitions into "
                "wiki-concepts, and any analysis tying ≥2 sources "
                "together into wiki-synthesis. Use [[<slug>]] wikilinks "
                "to cross-reference. NEVER call vault_update_note / "
                f"vault_append_note / vault_delete_note on '{note.slug}' "
                "— it is immutable; the repository will refuse."
            ),
        }


__all__ = [
    "ToolExecutionError",
    "VaultToolExecutor",
]
