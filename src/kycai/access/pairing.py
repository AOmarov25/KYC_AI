"""Redis-backed pairing code management.

Key schema
----------
pairing:telegram:{tid}   → JSON {code, expires_at}   TTL = pairing_code_ttl
pairing:code:{CODE}      → JSON {tid}                 TTL = pairing_code_ttl
pairing:pending_count    → integer (INCR/DECR)        TTL = 7200 s
"""

from __future__ import annotations

import json
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

# ── constants ─────────────────────────────────────────────────────────────────

# Unambiguous chars: no 0/O, no 1/I
ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CODE_LEN = 8
_PENDING_COUNT_KEY = "pairing:pending_count"
_PENDING_COUNT_TTL = 7200  # 2 hours


# ── data types ────────────────────────────────────────────────────────────────


@dataclass
class PairingInfo:
    tid: int
    code: str
    expires_at: datetime


# ── exceptions ────────────────────────────────────────────────────────────────


class PairingLimitError(Exception):
    """Raised when the global pending-pairing limit is reached."""


class PairingNotFoundError(Exception):
    """Raised when a lookup by code finds nothing."""


# ── internal helpers ──────────────────────────────────────────────────────────


def _key_tid(tid: int) -> str:
    return f"pairing:telegram:{tid}"


def _key_code(code: str) -> str:
    return f"pairing:code:{code}"


def _pack_info(code: str, expires_at: datetime) -> str:
    return json.dumps({"code": code, "expires_at": expires_at.isoformat()})


def _pack_tid(tid: int) -> str:
    return json.dumps({"tid": tid})


def _unpack_info(raw: str, tid: int) -> PairingInfo:
    data = json.loads(raw)
    return PairingInfo(
        tid=tid,
        code=data["code"],
        expires_at=datetime.fromisoformat(data["expires_at"]),
    )


# ── public API ────────────────────────────────────────────────────────────────


def generate_code() -> str:
    """Return a random 8-character pairing code from ALPHABET."""
    return "".join(secrets.choice(ALPHABET) for _ in range(CODE_LEN))


async def get_or_create_pairing(
    redis,
    tid: int,
    *,
    ttl_s: int,
    pending_limit: int,
) -> tuple[PairingInfo, bool]:
    """Return (PairingInfo, created).

    If a valid pairing for *tid* already exists, return it with created=False.
    Otherwise:
      - check pending_count < pending_limit, raise PairingLimitError if not
      - generate a unique code
      - atomically store both keys via pipeline
      - increment pending_count
    """
    key_tid = _key_tid(tid)

    # ── fast path: existing pairing ───────────────────────────────────────────
    raw = await redis.get(key_tid)
    if raw is not None:
        return _unpack_info(raw, tid), False

    # ── check pending limit ───────────────────────────────────────────────────
    count_raw = await redis.get(_PENDING_COUNT_KEY)
    count = int(count_raw) if count_raw is not None else 0
    if count >= pending_limit:
        raise PairingLimitError(f"Global pending-pairing limit ({pending_limit}) reached.")

    # ── generate a collision-free code ───────────────────────────────────────
    code = generate_code()
    while await redis.get(_key_code(code)) is not None:
        code = generate_code()

    expires_at = datetime.now(timezone.utc) + timedelta(seconds=ttl_s)
    info = PairingInfo(tid=tid, code=code, expires_at=expires_at)

    # ── batch-write via pipeline ──────────────────────────────────────────────
    async with redis.pipeline() as pipe:
        pipe.set(key_tid, _pack_info(code, expires_at), ex=ttl_s)
        pipe.set(_key_code(code), _pack_tid(tid), ex=ttl_s)
        pipe.incr(_PENDING_COUNT_KEY)
        pipe.expire(_PENDING_COUNT_KEY, _PENDING_COUNT_TTL)
        await pipe.execute()

    return info, True


async def get_pairing_by_code(redis, code: str) -> PairingInfo | None:
    """Look up a PairingInfo by its code string. Returns None if not found."""
    raw_code = await redis.get(_key_code(code))
    if raw_code is None:
        return None
    tid = json.loads(raw_code)["tid"]

    raw_info = await redis.get(_key_tid(tid))
    if raw_info is None:
        # code key exists but tid key expired — treat as not found
        return None

    return _unpack_info(raw_info, tid)


async def delete_pairing(redis, tid: int, code: str) -> None:
    """Remove both pairing keys and decrement pending_count.

    Safe to call on an already-deleted pairing (idempotent).
    """
    key_tid = _key_tid(tid)
    was_present = (await redis.get(key_tid)) is not None

    # Delete both keys atomically via pipeline
    async with redis.pipeline() as pipe:
        pipe.delete(key_tid)
        pipe.delete(_key_code(code))
        await pipe.execute()

    if was_present:
        new_count = await redis.decr(_PENDING_COUNT_KEY)
        if new_count < 0:
            await redis.set(_PENDING_COUNT_KEY, 0)


async def list_pending_pairings(redis) -> list[PairingInfo]:
    """Return all active pending-pairing records (scans Redis)."""
    results: list[PairingInfo] = []
    async for key in redis.scan_iter("pairing:telegram:*"):
        raw = await redis.get(key)
        if raw is None:
            continue
        try:
            tid = int(key.split(":")[-1])
            results.append(_unpack_info(raw, tid))
        except (json.JSONDecodeError, KeyError, ValueError):
            continue
    return results
