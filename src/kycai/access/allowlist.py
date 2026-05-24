"""Postgres-backed access status with Redis cache.

Redis key: access:status:{tid}  TTL 300 s
Values:    "approved" | "pending" | "denied"
"""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from kycai.access.pairing import delete_pairing
from kycai.db.models import AccessStatus, UserAccess

_CACHE_TTL = 300  # seconds


def _cache_key(tid: int) -> str:
    return f"access:status:{tid}"


# ── record management ─────────────────────────────────────────────────────────


async def ensure_record(session: AsyncSession, tid: int) -> None:
    """Create a user_access row for *tid* if one does not already exist."""
    stmt = pg_insert(UserAccess).values(telegram_id=tid).on_conflict_do_nothing()
    await session.execute(stmt)
    await session.commit()


# ── approval status ───────────────────────────────────────────────────────────


async def is_approved(session: AsyncSession, redis, tid: int) -> bool:
    """Return True if *tid* has approved status.

    Checks Redis cache first (TTL 300 s); falls back to Postgres and
    re-populates the cache.
    """
    cached = await redis.get(_cache_key(tid))
    if cached is not None:
        return cached == AccessStatus.approved.value

    result = await session.execute(select(UserAccess).where(UserAccess.telegram_id == tid))
    record: UserAccess | None = result.scalar_one_or_none()

    approved = record is not None and record.status == AccessStatus.approved
    status = record.status if record is not None else AccessStatus.pending
    await redis.set(_cache_key(tid), status.value, ex=_CACHE_TTL)
    return approved


# ── state transitions ─────────────────────────────────────────────────────────


async def approve(
    session: AsyncSession,
    redis,
    tid: int,
    approved_by: int | None,
    code: str | None,
) -> None:
    """Set *tid* status to approved.

    Upserts the user_access row, removes the pairing keys from Redis (if
    *code* is provided), and invalidates the status cache.
    """
    stmt = (
        pg_insert(UserAccess)
        .values(
            telegram_id=tid,
            status=AccessStatus.approved,
            approved_at=func.now(),
            approved_by=approved_by,
            last_pairing_code=code,
        )
        .on_conflict_do_update(
            index_elements=["telegram_id"],
            set_={
                "status": AccessStatus.approved,
                "approved_at": func.now(),
                "approved_by": approved_by,
                "last_pairing_code": code,
            },
        )
    )
    await session.execute(stmt)
    await session.commit()

    if code is not None:
        await delete_pairing(redis, tid, code)

    await redis.delete(_cache_key(tid))


async def deny(
    session: AsyncSession,
    redis,
    tid: int,
    denied_by: int | None,
    code: str | None,
) -> None:
    """Set *tid* status to denied."""
    stmt = (
        pg_insert(UserAccess)
        .values(
            telegram_id=tid,
            status=AccessStatus.denied,
            approved_by=denied_by,
            last_pairing_code=code,
        )
        .on_conflict_do_update(
            index_elements=["telegram_id"],
            set_={
                "status": AccessStatus.denied,
                "approved_at": None,
                "approved_by": denied_by,
                "last_pairing_code": code,
            },
        )
    )
    await session.execute(stmt)
    await session.commit()

    if code is not None:
        await delete_pairing(redis, tid, code)

    await redis.delete(_cache_key(tid))


# ── list helpers ──────────────────────────────────────────────────────────────


async def list_pending(session: AsyncSession, limit: int = 50) -> list[int]:
    """Return telegram_ids with pending status."""
    result = await session.execute(
        select(UserAccess.telegram_id).where(UserAccess.status == AccessStatus.pending).limit(limit)
    )
    return list(result.scalars())


async def list_approved(session: AsyncSession, limit: int = 50) -> list[int]:
    """Return telegram_ids with approved status."""
    result = await session.execute(
        select(UserAccess.telegram_id)
        .where(UserAccess.status == AccessStatus.approved)
        .limit(limit)
    )
    return list(result.scalars())
