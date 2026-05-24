from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import asyncpg


@dataclass
class IssuedCode:
    tid: int
    code: str
    code_id: str
    expires_at: datetime | None
    issued_at: datetime


class Database:
    def __init__(self, dsn: str):
        self._dsn = dsn
        self._pool: asyncpg.Pool | None = None

    async def connect(self) -> None:
        self._pool = await asyncpg.create_pool(self._dsn, min_size=1, max_size=10)
        await self._migrate()

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()

    @property
    def pool(self) -> asyncpg.Pool:
        if self._pool is None:
            raise RuntimeError('Database is not connected')
        return self._pool

    async def _migrate(self) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute(
                '''
                CREATE TABLE IF NOT EXISTS users (
                  tid BIGINT PRIMARY KEY,
                  username TEXT,
                  first_name TEXT,
                  last_name TEXT,
                  is_admin BOOLEAN NOT NULL DEFAULT FALSE,
                  first_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );

                CREATE TABLE IF NOT EXISTS issued_codes (
                  tid BIGINT PRIMARY KEY REFERENCES users(tid) ON DELETE CASCADE,
                  code TEXT NOT NULL,
                  code_id UUID NOT NULL,
                  max_uses INT NOT NULL,
                  expires_at TIMESTAMPTZ,
                  issued_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                  source TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS dm_failures (
                  tid BIGINT PRIMARY KEY,
                  username TEXT,
                  first_name TEXT,
                  last_name TEXT,
                  last_reason TEXT,
                  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );

                CREATE TABLE IF NOT EXISTS pending_referrals (
                  tid BIGINT PRIMARY KEY REFERENCES users(tid) ON DELETE CASCADE,
                  referral_code TEXT NOT NULL,
                  validated BOOLEAN NOT NULL DEFAULT FALSE,
                  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                '''
            )

    async def upsert_user(self, tid: int, username: str | None, first_name: str | None, last_name: str | None, is_admin: bool) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute(
                '''
                INSERT INTO users (tid, username, first_name, last_name, is_admin)
                VALUES ($1, $2, $3, $4, $5)
                ON CONFLICT (tid) DO UPDATE
                  SET username = EXCLUDED.username,
                      first_name = EXCLUDED.first_name,
                      last_name = EXCLUDED.last_name,
                      is_admin = EXCLUDED.is_admin,
                      updated_at = NOW();
                ''',
                tid,
                username,
                first_name,
                last_name,
                is_admin,
            )

    async def get_issued_code(self, tid: int) -> IssuedCode | None:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                '''
                SELECT tid, code, code_id::text as code_id, expires_at, issued_at
                FROM issued_codes
                WHERE tid = $1
                ''',
                tid,
            )
        if not row:
            return None
        return IssuedCode(**dict(row))

    async def save_issued_code(
        self,
        tid: int,
        code: str,
        code_id: str,
        max_uses: int,
        expires_at: datetime | None,
        source: str,
    ) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute(
                '''
                INSERT INTO issued_codes (tid, code, code_id, max_uses, expires_at, source)
                VALUES ($1, $2, $3::uuid, $4, $5, $6)
                ON CONFLICT (tid) DO NOTHING
                ''',
                tid,
                code,
                code_id,
                max_uses,
                expires_at,
                source,
            )

    async def count_codes_issued_since(self, since: datetime) -> int:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                'SELECT COUNT(*) AS n FROM issued_codes WHERE issued_at >= $1',
                since,
            )
        return int(row['n']) if row else 0

    async def save_dm_failure(self, tid: int, username: str | None, first_name: str | None, last_name: str | None, reason: str) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute(
                '''
                INSERT INTO dm_failures (tid, username, first_name, last_name, last_reason, updated_at)
                VALUES ($1, $2, $3, $4, $5, NOW())
                ON CONFLICT (tid) DO UPDATE
                  SET username = EXCLUDED.username,
                      first_name = EXCLUDED.first_name,
                      last_name = EXCLUDED.last_name,
                      last_reason = EXCLUDED.last_reason,
                      updated_at = NOW()
                ''',
                tid,
                username,
                first_name,
                last_name,
                reason,
            )

    async def upsert_pending_referral(
        self, tid: int, referral_code: str, validated: bool
    ) -> None:
        """Store a referral code captured during onboarding.

        ``validated=True`` means the main bot confirmed the code via
        ``/admin/referrals/validate``; the mint step trusts that flag
        rather than re-validating. ``ON CONFLICT`` lets the user
        change their mind and replace the code as long as the
        access-code hasn't been minted yet.
        """
        async with self.pool.acquire() as conn:
            await conn.execute(
                '''
                INSERT INTO pending_referrals (tid, referral_code, validated)
                VALUES ($1, $2, $3)
                ON CONFLICT (tid) DO UPDATE
                  SET referral_code = EXCLUDED.referral_code,
                      validated = EXCLUDED.validated,
                      created_at = NOW()
                ''',
                tid,
                referral_code,
                validated,
            )

    async def get_pending_referral(self, tid: int) -> str | None:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                'SELECT referral_code FROM pending_referrals WHERE tid = $1',
                tid,
            )
        if not row:
            return None
        return row['referral_code']

    async def now_utc(self) -> datetime:
        return datetime.now(timezone.utc)
