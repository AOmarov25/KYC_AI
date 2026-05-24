"""Tests for access control: pairing, gate policies (PR#3).

All tests are pure unit tests — no real Redis, no real Postgres.
FakeRedis stub is used for Redis; AsyncMock for SQLAlchemy sessions.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from kycai.access.gate import AccessGate
from kycai.access.pairing import (
    ALPHABET,
    CODE_LEN,
    PairingLimitError,
    delete_pairing,
    generate_code,
    get_or_create_pairing,
    get_pairing_by_code,
    list_pending_pairings,
)
from kycai.access.policy import DMPolicy, GateDecision
from tests.fake_redis import FakeRedis

# ── helpers ───────────────────────────────────────────────────────────────────


def _no_record_session() -> AsyncMock:
    """Mock session that returns no user_access record."""
    session = AsyncMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = None
    session.execute = AsyncMock(return_value=result)
    session.commit = AsyncMock()
    return session


def _gate_kwargs(**overrides):
    defaults = dict(
        policy=DMPolicy.pairing,
        admin_ids=set(),
        allow_from=set(),
        ttl_s=3600,
        pending_limit=5,
    )
    defaults.update(overrides)
    return defaults


# ── generate_code ─────────────────────────────────────────────────────────────


def test_generate_code_length() -> None:
    code = generate_code()
    assert len(code) == CODE_LEN


def test_generate_code_alphabet() -> None:
    for _ in range(50):
        code = generate_code()
        assert all(c in ALPHABET for c in code), f"bad char in {code!r}"


def test_generate_code_no_ambiguous_chars() -> None:
    """0, O, 1, I must never appear."""
    for _ in range(200):
        code = generate_code()
        assert not any(c in "01OI" for c in code), f"ambiguous char in {code!r}"


# ── get_or_create_pairing ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_new_user_pairing_created_and_reused() -> None:
    redis = FakeRedis()

    info1, created1 = await get_or_create_pairing(redis, tid=1001, ttl_s=3600, pending_limit=5)
    assert created1 is True
    assert len(info1.code) == CODE_LEN
    assert all(c in ALPHABET for c in info1.code)
    assert info1.tid == 1001

    # Second call for same tid → reuse
    info2, created2 = await get_or_create_pairing(redis, tid=1001, ttl_s=3600, pending_limit=5)
    assert created2 is False
    assert info2.code == info1.code
    assert info2.tid == 1001


@pytest.mark.asyncio
async def test_different_tids_get_different_codes() -> None:
    redis = FakeRedis()
    info_a, _ = await get_or_create_pairing(redis, tid=2001, ttl_s=3600, pending_limit=10)
    info_b, _ = await get_or_create_pairing(redis, tid=2002, ttl_s=3600, pending_limit=10)
    assert info_a.code != info_b.code


@pytest.mark.asyncio
async def test_pairing_pending_count_incremented() -> None:
    redis = FakeRedis()
    for i in range(3):
        await get_or_create_pairing(redis, tid=3000 + i, ttl_s=3600, pending_limit=10)
    count = int(await redis.get("pairing:pending_count") or 0)
    assert count == 3


@pytest.mark.asyncio
async def test_pairing_pending_limit_enforced() -> None:
    redis = FakeRedis()
    limit = 3
    for i in range(limit):
        await get_or_create_pairing(redis, tid=4000 + i, ttl_s=3600, pending_limit=limit)

    with pytest.raises(PairingLimitError):
        await get_or_create_pairing(redis, tid=4999, ttl_s=3600, pending_limit=limit)


@pytest.mark.asyncio
async def test_pairing_reuse_does_not_increment_count() -> None:
    redis = FakeRedis()
    for _ in range(3):
        await get_or_create_pairing(redis, tid=5001, ttl_s=3600, pending_limit=10)
    count = int(await redis.get("pairing:pending_count") or 0)
    assert count == 1  # reuse never increments


# ── get_pairing_by_code ───────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_get_pairing_by_code_found() -> None:
    redis = FakeRedis()
    info, _ = await get_or_create_pairing(redis, tid=6001, ttl_s=3600, pending_limit=10)
    found = await get_pairing_by_code(redis, info.code)
    assert found is not None
    assert found.tid == 6001
    assert found.code == info.code


@pytest.mark.asyncio
async def test_get_pairing_by_code_not_found() -> None:
    redis = FakeRedis()
    assert await get_pairing_by_code(redis, "NOTEXIST") is None


# ── delete_pairing ────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_delete_pairing_decrements_count() -> None:
    redis = FakeRedis()
    info, _ = await get_or_create_pairing(redis, tid=7001, ttl_s=3600, pending_limit=10)
    count_before = int(await redis.get("pairing:pending_count") or 0)
    await delete_pairing(redis, tid=7001, code=info.code)
    count_after = int(await redis.get("pairing:pending_count") or 0)
    assert count_after == count_before - 1


@pytest.mark.asyncio
async def test_delete_pairing_removes_keys() -> None:
    redis = FakeRedis()
    info, _ = await get_or_create_pairing(redis, tid=7002, ttl_s=3600, pending_limit=10)
    await delete_pairing(redis, tid=7002, code=info.code)
    assert await redis.get("pairing:telegram:7002") is None
    assert await redis.get(f"pairing:code:{info.code}") is None


@pytest.mark.asyncio
async def test_delete_pairing_idempotent() -> None:
    redis = FakeRedis()
    info, _ = await get_or_create_pairing(redis, tid=7003, ttl_s=3600, pending_limit=10)
    await delete_pairing(redis, tid=7003, code=info.code)
    await delete_pairing(redis, tid=7003, code=info.code)  # second call: no-op
    count = int(await redis.get("pairing:pending_count") or 0)
    assert count >= 0


# ── list_pending_pairings ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_list_pending_pairings() -> None:
    redis = FakeRedis()
    for i in range(3):
        await get_or_create_pairing(redis, tid=8000 + i, ttl_s=3600, pending_limit=10)
    pending = await list_pending_pairings(redis)
    tids = {p.tid for p in pending}
    assert {8000, 8001, 8002}.issubset(tids)


# ── AccessGate policies ───────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_admin_always_allowed() -> None:
    redis = FakeRedis()
    session = _no_record_session()
    decision = await AccessGate.check(
        tid=111, session=session, redis=redis, **_gate_kwargs(admin_ids={111})
    )
    assert decision.decision == "allow"
    assert decision.message is None


@pytest.mark.asyncio
async def test_allow_from_auto_approves_and_allows() -> None:
    redis = FakeRedis()
    session = _no_record_session()
    decision = await AccessGate.check(
        tid=222, session=session, redis=redis, **_gate_kwargs(allow_from={222})
    )
    assert decision.decision == "allow"
    # ensure_record + approve were both called
    assert session.execute.call_count >= 1


@pytest.mark.asyncio
async def test_disabled_policy_ignores() -> None:
    redis = FakeRedis()
    session = _no_record_session()
    decision = await AccessGate.check(
        tid=333, session=session, redis=redis, **_gate_kwargs(policy=DMPolicy.disabled)
    )
    assert decision == GateDecision(decision="ignore")
    session.execute.assert_not_called()


@pytest.mark.asyncio
async def test_open_policy_allows_unapproved() -> None:
    redis = FakeRedis()
    session = AsyncMock()
    decision = await AccessGate.check(
        tid=444, session=session, redis=redis, **_gate_kwargs(policy=DMPolicy.open)
    )
    assert decision.decision == "allow"
    # is_approved is never reached for open policy
    session.execute.assert_not_called()


@pytest.mark.asyncio
async def test_allowlist_policy_denies_unapproved() -> None:
    redis = FakeRedis()
    session = _no_record_session()
    decision = await AccessGate.check(
        tid=555, session=session, redis=redis, **_gate_kwargs(policy=DMPolicy.allowlist)
    )
    assert decision.decision == "block"
    assert "запрещён" in (decision.message or "")
    assert decision.code is None


@pytest.mark.asyncio
async def test_pairing_blocks_new_user_with_code() -> None:
    redis = FakeRedis()
    session = _no_record_session()
    decision = await AccessGate.check(tid=666, session=session, redis=redis, **_gate_kwargs())
    assert decision.decision == "block"
    assert decision.code is not None
    assert len(decision.code) == CODE_LEN
    assert decision.message is not None


@pytest.mark.asyncio
async def test_pairing_reuses_code_on_second_contact() -> None:
    redis = FakeRedis()
    session = _no_record_session()

    d1 = await AccessGate.check(tid=777, session=session, redis=redis, **_gate_kwargs())
    d2 = await AccessGate.check(tid=777, session=session, redis=redis, **_gate_kwargs())
    assert d1.code == d2.code
    assert "ожидает" in (d2.message or "")  # second message says "waiting"


@pytest.mark.asyncio
async def test_pairing_limit_error_message() -> None:
    redis = FakeRedis()
    session = _no_record_session()
    limit = 2
    # Fill up pending slots with OTHER users
    for i in range(limit):
        await get_or_create_pairing(redis, tid=9000 + i, ttl_s=3600, pending_limit=limit)

    decision = await AccessGate.check(
        tid=9999, session=session, redis=redis, **_gate_kwargs(pending_limit=limit)
    )
    assert decision.decision == "block"
    assert "Слишком много" in (decision.message or "")


@pytest.mark.asyncio
async def test_approve_sets_status_and_allows() -> None:
    """Full pairing → (simulate) approve → second gate check allows."""
    redis = FakeRedis()
    session = _no_record_session()

    # First contact: get pairing code
    d1 = await AccessGate.check(tid=1234, session=session, redis=redis, **_gate_kwargs())
    assert d1.decision == "block"
    assert d1.code is not None

    # Simulate admin approval: write "approved" into Redis cache
    # (real approval goes through allowlist.approve() which also sets DB)
    await redis.set("access:status:1234", "approved", ex=300)

    # Second contact: should be allowed now (cache hit in is_approved)
    d2 = await AccessGate.check(tid=1234, session=session, redis=redis, **_gate_kwargs())
    assert d2.decision == "allow"
