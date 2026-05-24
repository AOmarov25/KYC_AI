"""Raw-SQL repository over ``cloud_connections`` and
``cloud_ingest_subscriptions``.

We deliberately avoid adding these tables to ``kycai.db.models`` until
the ``rename`` and ``feat/group-chats`` branches merge into ``master``
(see ``docs/plans/cloud-integrations.md`` §6).  The cost is one
self-contained SQL module here; the upside is that ``models.py`` stays
quiet while two other large tracks are landing on top of it.

The functions accept a SQLAlchemy ``AsyncSession`` — the same one the
bot already threads through every handler — so cloud writes commit in
the same transaction as whatever triggered them, and tests can rely on
the same in-memory / Postgres fixtures the rest of the suite uses.

When the integration time comes, swapping this module for ORM is
mechanical: same fields, same signatures.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession


# ----------------------------- value objects -------------------------------


@dataclass
class CloudConnection:
    id: uuid.UUID
    user_tid: int
    provider: str
    account_id: str
    account_label: str | None
    refresh_token_enc: bytes
    access_token_enc: bytes | None
    access_expires_at: datetime | None
    scopes: list[str]
    status: str
    last_error: str | None
    created_at: datetime
    updated_at: datetime


@dataclass
class CloudIngestSubscription:
    id: uuid.UUID
    connection_id: uuid.UUID
    user_tid: int
    resource_kind: str
    resource_id: str
    resource_label: str | None
    last_synced_at: datetime | None
    next_sync_at: datetime
    cursor: str | None
    error_count: int
    last_error: str | None
    status: str
    created_at: datetime


def _row_to_connection(row: Any) -> CloudConnection:
    return CloudConnection(
        id=row.id,
        user_tid=row.user_tid,
        provider=row.provider,
        account_id=row.account_id,
        account_label=row.account_label,
        refresh_token_enc=bytes(row.refresh_token_enc),
        access_token_enc=(
            bytes(row.access_token_enc)
            if row.access_token_enc is not None
            else None
        ),
        access_expires_at=row.access_expires_at,
        scopes=list(row.scopes) if row.scopes else [],
        status=row.status,
        last_error=row.last_error,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _row_to_subscription(row: Any) -> CloudIngestSubscription:
    return CloudIngestSubscription(
        id=row.id,
        connection_id=row.connection_id,
        user_tid=row.user_tid,
        resource_kind=row.resource_kind,
        resource_id=row.resource_id,
        resource_label=row.resource_label,
        last_synced_at=row.last_synced_at,
        next_sync_at=row.next_sync_at,
        cursor=row.cursor,
        error_count=row.error_count,
        last_error=row.last_error,
        status=row.status,
        created_at=row.created_at,
    )


# ----------------------------- connections ---------------------------------


async def upsert_connection(
    session: AsyncSession,
    *,
    user_tid: int,
    provider: str,
    account_id: str,
    refresh_token_enc: bytes,
    access_token_enc: bytes | None = None,
    access_expires_at: datetime | None = None,
    scopes: list[str] | None = None,
    account_label: str | None = None,
) -> CloudConnection:
    """Insert-or-update a connection on the unique
    ``(user_tid, provider, account_id)`` key.  Re-consenting after a
    refresh-token revoke or scope upgrade reuses the same row."""
    stmt = sa.text(
        """
        INSERT INTO cloud_connections (
            user_tid, provider, account_id, account_label,
            refresh_token_enc, access_token_enc, access_expires_at,
            scopes, status, updated_at
        )
        VALUES (
            :user_tid, :provider, :account_id, :account_label,
            :refresh_token_enc, :access_token_enc, :access_expires_at,
            CAST(:scopes AS text[]), 'active', NOW()
        )
        ON CONFLICT (user_tid, provider, account_id) DO UPDATE SET
            account_label = EXCLUDED.account_label,
            refresh_token_enc = EXCLUDED.refresh_token_enc,
            access_token_enc = EXCLUDED.access_token_enc,
            access_expires_at = EXCLUDED.access_expires_at,
            scopes = EXCLUDED.scopes,
            status = 'active',
            last_error = NULL,
            updated_at = NOW()
        RETURNING *
        """
    )
    result = await session.execute(
        stmt,
        {
            "user_tid": user_tid,
            "provider": provider,
            "account_id": account_id,
            "account_label": account_label,
            "refresh_token_enc": refresh_token_enc,
            "access_token_enc": access_token_enc,
            "access_expires_at": access_expires_at,
            "scopes": scopes or [],
        },
    )
    row = result.mappings().one()
    return _row_to_connection(_AsAttr(row))


async def get_connection(
    session: AsyncSession,
    *,
    user_tid: int,
    provider: str,
) -> CloudConnection | None:
    """Most recent active connection for ``(user_tid, provider)``.
    V1 enforces one-per-user-per-provider; if multiple ``active`` rows
    exist (data corruption) we return the latest by ``updated_at``."""
    stmt = sa.text(
        """
        SELECT * FROM cloud_connections
        WHERE user_tid = :user_tid
          AND provider = :provider
          AND status = 'active'
        ORDER BY updated_at DESC
        LIMIT 1
        """
    )
    result = await session.execute(
        stmt, {"user_tid": user_tid, "provider": provider}
    )
    row = result.mappings().one_or_none()
    return _row_to_connection(_AsAttr(row)) if row else None


async def list_connections(
    session: AsyncSession, *, user_tid: int
) -> list[CloudConnection]:
    """All active connections for a user, across providers."""
    stmt = sa.text(
        """
        SELECT * FROM cloud_connections
        WHERE user_tid = :user_tid AND status = 'active'
        ORDER BY provider
        """
    )
    result = await session.execute(stmt, {"user_tid": user_tid})
    return [_row_to_connection(_AsAttr(r)) for r in result.mappings().all()]


async def mark_connection_status(
    session: AsyncSession,
    *,
    connection_id: uuid.UUID,
    status: str,
    last_error: str | None = None,
) -> None:
    """Flip ``status`` (``active`` | ``revoked`` | ``error``) and
    optionally record ``last_error``.  Used on 401-from-provider, on
    user-initiated ``/disconnect``, or by the I8 admin revoker."""
    stmt = sa.text(
        """
        UPDATE cloud_connections
        SET status = :status,
            last_error = :last_error,
            updated_at = NOW()
        WHERE id = :id
        """
    )
    await session.execute(
        stmt,
        {
            "id": connection_id,
            "status": status,
            "last_error": last_error,
        },
    )


async def update_access_token(
    session: AsyncSession,
    *,
    connection_id: uuid.UUID,
    access_token_enc: bytes,
    access_expires_at: datetime,
) -> None:
    """Persist a freshly-refreshed access token (encrypted)."""
    stmt = sa.text(
        """
        UPDATE cloud_connections
        SET access_token_enc = :access_token_enc,
            access_expires_at = :access_expires_at,
            updated_at = NOW()
        WHERE id = :id
        """
    )
    await session.execute(
        stmt,
        {
            "id": connection_id,
            "access_token_enc": access_token_enc,
            "access_expires_at": access_expires_at,
        },
    )


# ----------------------------- subscriptions -------------------------------


async def add_subscription(
    session: AsyncSession,
    *,
    connection_id: uuid.UUID,
    user_tid: int,
    resource_kind: str,
    resource_id: str,
    resource_label: str | None = None,
) -> CloudIngestSubscription:
    """Subscribe an active connection to a specific folder / repo /
    channel for ingest.  Idempotent on the unique resource key."""
    stmt = sa.text(
        """
        INSERT INTO cloud_ingest_subscriptions (
            connection_id, user_tid, resource_kind, resource_id,
            resource_label
        )
        VALUES (
            :connection_id, :user_tid, :resource_kind, :resource_id,
            :resource_label
        )
        ON CONFLICT (connection_id, resource_kind, resource_id) DO UPDATE
        SET resource_label = EXCLUDED.resource_label,
            status = 'active'
        RETURNING *
        """
    )
    result = await session.execute(
        stmt,
        {
            "connection_id": connection_id,
            "user_tid": user_tid,
            "resource_kind": resource_kind,
            "resource_id": resource_id,
            "resource_label": resource_label,
        },
    )
    row = result.mappings().one()
    return _row_to_subscription(_AsAttr(row))


async def list_subscriptions(
    session: AsyncSession, *, user_tid: int
) -> list[CloudIngestSubscription]:
    """All active subscriptions for a user, ordered by next-sync."""
    stmt = sa.text(
        """
        SELECT * FROM cloud_ingest_subscriptions
        WHERE user_tid = :user_tid AND status = 'active'
        ORDER BY next_sync_at
        """
    )
    result = await session.execute(stmt, {"user_tid": user_tid})
    return [
        _row_to_subscription(_AsAttr(r))
        for r in result.mappings().all()
    ]


async def due_subscriptions(
    session: AsyncSession, *, batch: int = 10
) -> list[CloudIngestSubscription]:
    """The next batch of subscriptions ready to sync.  Used by the I7
    ingest worker; uses ``SKIP LOCKED`` so multiple workers (when we
    fan out later) don't fight over the same rows."""
    stmt = sa.text(
        """
        SELECT * FROM cloud_ingest_subscriptions
        WHERE status = 'active' AND next_sync_at <= NOW()
        ORDER BY next_sync_at
        LIMIT :batch
        FOR UPDATE SKIP LOCKED
        """
    )
    result = await session.execute(stmt, {"batch": batch})
    return [
        _row_to_subscription(_AsAttr(r))
        for r in result.mappings().all()
    ]


async def remove_subscription(
    session: AsyncSession,
    *,
    subscription_id: uuid.UUID,
    user_tid: int,
) -> bool:
    """Soft-delete (``status='deleted'``).  The actual row stays so the
    ingest worker can run a one-shot purge of corresponding
    ``note_chunks``.  Returns ``True`` if a row was touched."""
    stmt = sa.text(
        """
        UPDATE cloud_ingest_subscriptions
        SET status = 'deleted'
        WHERE id = :id AND user_tid = :user_tid AND status != 'deleted'
        """
    )
    result = await session.execute(
        stmt, {"id": subscription_id, "user_tid": user_tid}
    )
    return result.rowcount > 0


# ----------------------------- helpers -------------------------------------


class _AsAttr:
    """Tiny shim turning a SQLAlchemy row-mapping into attribute access
    so ``_row_to_*`` helpers can use either ``.field`` or ``["field"]``
    interchangeably.  Cheaper than building a Pydantic model per row."""

    __slots__ = ("_m",)

    def __init__(self, mapping: Any) -> None:
        self._m = mapping

    def __getattr__(self, name: str) -> Any:
        try:
            return self._m[name]
        except (KeyError, TypeError) as exc:
            raise AttributeError(name) from exc
