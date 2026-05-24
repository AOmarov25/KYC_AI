"""Cross-provider RAG ingest worker (Phase I7).

Polls ``cloud_ingest_subscriptions`` for rows whose ``next_sync_at``
has elapsed, builds a per-user adapter, fetches the resources, chunks
the resulting text, and upserts into ``cloud_chunks``.

V1 does NOT generate embeddings — it stores text + Postgres TSVECTOR.
A V2 follow-up wires this into the Phase 8B HNSW + BM25 + RRF
retrieval, once the integrations branch has merged into master.

The loop is intentionally simple:

* Pick up to 10 due rows per cycle with ``FOR UPDATE SKIP LOCKED`` so
  multiple workers (when we fan out later) don't fight over rows.
* On success, reschedule with the base sync interval (default 30
  minutes).  On error, exponential backoff up to 6 hours.
* The whole loop sleeps for `sleep_between_cycles_s` after each pass.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Awaitable, Callable

import structlog
import sqlalchemy as sa

from kycai.config.settings import Settings, get_settings
from kycai.integrations.adapter_factory import (
    ConnectionMissing,
    ConnectionRevoked,
    build_adapter,
)
from kycai.integrations.oauth_http import OAuthExchangeError
from kycai.integrations.provider_base import (
    CloudFile,
    CloudReadResult,
    IntegrationError,
    IntegrationUnavailable,
)
from kycai.integrations.repository import (
    CloudIngestSubscription,
    due_subscriptions,
)


log = structlog.get_logger(__name__)


# ----------------------------- tunables ------------------------------------


@dataclass(frozen=True)
class IngestConfig:
    """Knobs the worker reads at start-up.  Default values match plan
    §5 phase I7 — base 30 min, max 6 h, batch 10."""
    sleep_between_cycles_s: int = 30
    batch_size: int = 10
    base_interval_s: int = 30 * 60
    max_backoff_s: int = 6 * 3600
    chunk_chars: int = 1500
    chunk_overlap: int = 150


# ----------------------------- public API ----------------------------------


async def run_ingest_loop(
    *,
    session_factory: Callable[[], Any],
    settings: Settings | None = None,
    config: IngestConfig | None = None,
    stop_event: asyncio.Event | None = None,
) -> None:
    """Run forever (or until ``stop_event`` fires).  Always spawned
    from ``main.py`` lifespan as an ``asyncio.create_task``."""
    cfg = config or IngestConfig()
    s = settings or get_settings()
    if not s.cloud_integrations_enabled:
        log.info("cloud_ingest.disabled")
        return
    log.info(
        "cloud_ingest.starting",
        sleep_s=cfg.sleep_between_cycles_s,
        batch=cfg.batch_size,
    )
    stop = stop_event or asyncio.Event()
    while not stop.is_set():
        try:
            await process_one_cycle(
                session_factory=session_factory,
                settings=s,
                config=cfg,
            )
        except Exception:
            log.exception("cloud_ingest.cycle_failed")
        # asyncio.wait_for() with timeout to allow stop_event interrupt.
        with suppress(asyncio.TimeoutError):
            await asyncio.wait_for(
                stop.wait(), timeout=cfg.sleep_between_cycles_s
            )
    log.info("cloud_ingest.stopped")


async def process_one_cycle(
    *,
    session_factory: Callable[[], Any],
    settings: Settings | None = None,
    config: IngestConfig | None = None,
) -> int:
    """One pass over due subscriptions.  Returns the count processed.

    Each subscription gets its own transaction so a failure in one
    doesn't poison the rest of the batch.
    """
    cfg = config or IngestConfig()
    s = settings or get_settings()

    async with session_factory() as session:
        subs = await due_subscriptions(session, batch=cfg.batch_size)
    if not subs:
        _emit_lag_metric([])
        return 0

    _emit_lag_metric(subs)

    processed = 0
    for sub in subs:
        try:
            async with session_factory() as session:
                await _ingest_one(
                    sub,
                    session=session,
                    settings=s,
                    config=cfg,
                )
            processed += 1
        except Exception:
            log.exception(
                "cloud_ingest.subscription_failed",
                sub_id=str(sub.id),
                provider=_provider_of(sub, session_factory),
            )
    return processed


# ----------------------------- per-sub flow --------------------------------


async def _ingest_one(
    sub: CloudIngestSubscription,
    *,
    session: Any,
    settings: Settings,
    config: IngestConfig,
) -> None:
    """Fetch + chunk + persist for a single subscription, then
    reschedule.  The connection row is looked up here (rather than in
    `due_subscriptions`) so each sub's transaction is independent."""

    # Resolve the provider via the connection FK.
    provider_row = await session.execute(
        sa.text(
            "SELECT provider FROM cloud_connections WHERE id = :id"
        ),
        {"id": sub.connection_id},
    )
    row = provider_row.mappings().one_or_none()
    if row is None:
        await _reschedule_error(
            session, sub, reason="connection row missing", config=config
        )
        return
    provider = row["provider"]

    try:
        adapter = await build_adapter(
            session,
            user_tid=sub.user_tid,
            provider=provider,
            settings=settings,
        )
    except (ConnectionMissing, ConnectionRevoked) as exc:
        await _reschedule_error(
            session, sub, reason=str(exc), config=config, fatal=True
        )
        return
    except (IntegrationUnavailable, OAuthExchangeError) as exc:
        await _reschedule_error(
            session, sub, reason=str(exc), config=config
        )
        return

    # Walk the resource — folder vs file is encoded in resource_kind.
    files = await _walk(adapter, sub)

    written = 0
    for cf in files:
        try:
            result = await adapter.read_resource(cf.id)
            written += await _persist_chunks(
                session,
                subscription=sub,
                provider=provider,
                resource=cf,
                read=result,
                config=config,
            )
        except IntegrationError:
            log.warning(
                "cloud_ingest.file_failed",
                sub_id=str(sub.id),
                file_id=cf.id,
            )
            continue

    await _reschedule_success(
        session, sub, files_seen=len(files), chunks=written, config=config
    )
    await session.commit()
    log.info(
        "cloud_ingest.sub_ok",
        sub_id=str(sub.id),
        provider=provider,
        files=len(files),
        chunks=written,
    )


# ----------------------------- walking ------------------------------------


async def _walk(
    adapter: Any, sub: CloudIngestSubscription
) -> list[CloudFile]:
    """Return the list of files to ingest for this cycle.

    ``resource_kind`` semantics:

    * ``"folder"`` — list the folder's direct children, filter to
      files (non-folder) modified since ``last_synced_at``.
    * ``"file"`` — the ``resource_id`` is a single file id; return it.
    * ``"repo"`` (GitHub) — V1 best-effort: returns the README via
      read_resource; richer repo walking lands in V2.
    * ``"channel"`` (Slack) — return the channel as a single CloudFile
      whose id is the channel id; the adapter's read_resource will
      render recent messages.

    Cursor-based delta (Drive ``changes.list``, Dropbox
    ``list_folder/continue``, etc.) is also V2 — V1 polls and filters.
    """
    if sub.resource_kind == "file":
        return [
            CloudFile(
                id=sub.resource_id,
                name=sub.resource_label or sub.resource_id,
                path=None,
                is_folder=False,
            )
        ]
    if sub.resource_kind in ("channel", "repo"):
        return [
            CloudFile(
                id=sub.resource_id,
                name=sub.resource_label or sub.resource_id,
                path=None,
                is_folder=False,
            )
        ]
    # folder (storage providers) — list + filter to plain files
    children = await adapter.list_resources(sub.resource_id, limit=200)
    cutoff = sub.last_synced_at
    out: list[CloudFile] = []
    for c in children:
        if c.is_folder:
            continue
        if cutoff and c.modified_at and c.modified_at <= cutoff:
            continue
        out.append(c)
    return out


# ----------------------------- chunking + persistence ---------------------


async def _persist_chunks(
    session: Any,
    *,
    subscription: CloudIngestSubscription,
    provider: str,
    resource: CloudFile,
    read: CloudReadResult,
    config: IngestConfig,
) -> int:
    """Upsert chunks into ``cloud_chunks``.  Binary / non-textual reads
    are skipped (no text to index).  Returns the number of chunks
    written."""
    if read.text is None:
        return 0
    chunks = _chunk_text(
        read.text,
        size=config.chunk_chars,
        overlap=config.chunk_overlap,
    )
    if not chunks:
        return 0

    # Delete stale chunks for this resource (full re-ingest semantics
    # — keeps the table simple; V2 can switch to delta-aware updates
    # once the embedding pipeline lands and re-embedding becomes
    # expensive).
    await session.execute(
        sa.text(
            "DELETE FROM cloud_chunks "
            "WHERE subscription_id = :sid AND resource_id = :rid"
        ),
        {"sid": subscription.id, "rid": resource.id},
    )

    for idx, chunk in enumerate(chunks):
        await session.execute(
            sa.text(
                """
                INSERT INTO cloud_chunks (
                    subscription_id, user_tid, provider, resource_id,
                    resource_label, chunk_index, content
                ) VALUES (
                    :sid, :uid, :prov, :rid, :rlabel, :idx, :content
                )
                """
            ),
            {
                "sid": subscription.id,
                "uid": subscription.user_tid,
                "prov": provider,
                "rid": resource.id,
                "rlabel": resource.name,
                "idx": idx,
                "content": chunk,
            },
        )
    return len(chunks)


def _chunk_text(text: str, *, size: int, overlap: int) -> list[str]:
    """Naive char-based chunker with a fixed window + overlap.  Good
    enough for a coarse RAG layer; a smarter Markdown / code-aware
    chunker can swap in later without touching the worker."""
    if not text:
        return []
    if size <= 0:
        return [text]
    out: list[str] = []
    step = max(size - max(0, overlap), 1)
    for i in range(0, len(text), step):
        chunk = text[i : i + size]
        if chunk.strip():
            out.append(chunk)
        if i + size >= len(text):
            break
    return out


# ----------------------------- scheduling ---------------------------------


async def _reschedule_success(
    session: Any,
    sub: CloudIngestSubscription,
    *,
    files_seen: int,
    chunks: int,
    config: IngestConfig,
) -> None:
    now = datetime.now(UTC)
    await session.execute(
        sa.text(
            """
            UPDATE cloud_ingest_subscriptions
            SET last_synced_at = NOW(),
                next_sync_at = NOW() + (:interval || ' seconds')::interval,
                error_count = 0,
                last_error = NULL
            WHERE id = :id
            """
        ),
        {"id": sub.id, "interval": str(config.base_interval_s)},
    )


async def _reschedule_error(
    session: Any,
    sub: CloudIngestSubscription,
    *,
    reason: str,
    config: IngestConfig,
    fatal: bool = False,
) -> None:
    """Exponential backoff with cap.  ``fatal=True`` flips status to
    ``error`` so the user-facing /ingest list shows a clear stop sign
    rather than the sub silently disappearing into the backoff tail."""
    backoff = min(
        config.base_interval_s * (2 ** max(0, sub.error_count)),
        config.max_backoff_s,
    )
    status = "error" if fatal else sub.status
    await session.execute(
        sa.text(
            """
            UPDATE cloud_ingest_subscriptions
            SET next_sync_at = NOW() + (:backoff || ' seconds')::interval,
                error_count = error_count + 1,
                last_error = :err,
                status = :status
            WHERE id = :id
            """
        ),
        {
            "id": sub.id,
            "backoff": str(backoff),
            "err": reason[:300],
            "status": status,
        },
    )
    await session.commit()


# ----------------------------- helpers -------------------------------------


def _emit_lag_metric(subs: list[CloudIngestSubscription]) -> None:
    """Set ``cloud_ingest_lag_seconds`` to the max lag observed in
    the batch.  Empty batch → 0 (nothing's overdue)."""
    try:
        from kycai.observability.integrations_metrics import set_ingest_lag
    except ImportError:
        return
    if not subs:
        set_ingest_lag(0.0)
        return
    now = datetime.now(UTC)
    max_lag = max(
        (now - s.next_sync_at).total_seconds()
        for s in subs
        if s.next_sync_at is not None and s.next_sync_at <= now
    )
    set_ingest_lag(max(0.0, max_lag))


def _provider_of(sub: CloudIngestSubscription, _: Any) -> str:
    """Best-effort provider label for logging when we don't have a
    DB session handy.  The real lookup happens inside ``_ingest_one``
    where we have the connection row."""
    return getattr(sub, "_provider_cache", "unknown")
