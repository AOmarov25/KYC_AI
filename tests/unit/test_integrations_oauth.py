"""Unit tests for ``kycai.integrations.oauth`` — state-machine only.

No HTTP, no real Redis.  Uses the existing in-tree ``FakeRedis`` stub
extended with one missing command (``getdel``) — the real OAuthFlow
path calls ``getdel`` on Redis 6.2+, and falling back through a
non-atomic pipeline would not be exercised in tests otherwise.
"""

from __future__ import annotations

import pytest

from kycai.integrations.oauth import (
    OAuthFlow,
    OAuthStateExpired,
    OAuthStateInvalid,
    STATE_KEY_PREFIX,
)
from tests.fake_redis import FakeRedis


# Patch FakeRedis at import time with the one extra command we need
# (real Redis ≥6.2 has GETDEL — the production code uses it; the test
# stub gains it here so the fast path is what we test).
async def _fake_getdel(self: FakeRedis, key: str):  # type: ignore[no-untyped-def]
    if self._is_expired(key):  # type: ignore[attr-defined]
        self._data.pop(key, None)  # type: ignore[attr-defined]
        self._expiry.pop(key, None)  # type: ignore[attr-defined]
        return None
    value = self._data.pop(key, None)  # type: ignore[attr-defined]
    self._expiry.pop(key, None)  # type: ignore[attr-defined]
    return value


FakeRedis.getdel = _fake_getdel  # type: ignore[attr-defined]


# ----------------------------- fixtures ------------------------------------


@pytest.fixture()
def redis() -> FakeRedis:
    return FakeRedis()


@pytest.fixture()
def flow(redis: FakeRedis) -> OAuthFlow:
    return OAuthFlow(redis)


# ----------------------------- creation ------------------------------------


@pytest.mark.asyncio
async def test_create_state_returns_urlsafe_token(flow: OAuthFlow) -> None:
    token = await flow.create_state(user_tid=123, provider="gdrive")
    assert isinstance(token, str)
    assert len(token) >= 32
    # urlsafe_b64 alphabet — no '+' or '/'
    assert all(c.isalnum() or c in "-_" for c in token)


@pytest.mark.asyncio
async def test_create_state_persists_payload(
    flow: OAuthFlow, redis: FakeRedis
) -> None:
    token = await flow.create_state(
        user_tid=42,
        provider="dropbox",
        intent="scope_upgrade",
        code_verifier="abc123",
    )
    raw = await redis.get(STATE_KEY_PREFIX + token)
    assert raw is not None
    assert '"user_tid":42' in raw
    assert '"provider":"dropbox"' in raw
    assert '"intent":"scope_upgrade"' in raw
    assert '"code_verifier":"abc123"' in raw


@pytest.mark.asyncio
async def test_create_state_unique_tokens(flow: OAuthFlow) -> None:
    tokens = {
        await flow.create_state(user_tid=1, provider="gdrive")
        for _ in range(20)
    }
    assert len(tokens) == 20


# ----------------------------- happy path ----------------------------------


@pytest.mark.asyncio
async def test_consume_state_happy_path(flow: OAuthFlow) -> None:
    token = await flow.create_state(
        user_tid=7, provider="gdrive", intent="connect"
    )
    record = await flow.consume_state(token, expected_provider="gdrive")
    assert record.user_tid == 7
    assert record.provider == "gdrive"
    assert record.intent == "connect"
    assert record.token == token


@pytest.mark.asyncio
async def test_pkce_code_verifier_roundtrip(flow: OAuthFlow) -> None:
    verifier = "x" * 64
    token = await flow.create_state(
        user_tid=1, provider="dropbox", code_verifier=verifier
    )
    record = await flow.consume_state(token)
    assert record.code_verifier == verifier


# ----------------------------- single-use / replay -------------------------


@pytest.mark.asyncio
async def test_consume_state_is_single_use(flow: OAuthFlow) -> None:
    token = await flow.create_state(user_tid=1, provider="gdrive")
    # First consume succeeds…
    await flow.consume_state(token)
    # …second is rejected even though it's only seconds later.
    with pytest.raises(OAuthStateExpired):
        await flow.consume_state(token)


@pytest.mark.asyncio
async def test_consume_unknown_token(flow: OAuthFlow) -> None:
    with pytest.raises(OAuthStateExpired):
        await flow.consume_state("never-issued")


@pytest.mark.asyncio
async def test_consume_empty_token(flow: OAuthFlow) -> None:
    with pytest.raises(OAuthStateExpired):
        await flow.consume_state("")


# ----------------------------- provider mismatch ---------------------------


@pytest.mark.asyncio
async def test_consume_state_wrong_provider(flow: OAuthFlow) -> None:
    token = await flow.create_state(user_tid=1, provider="gdrive")
    with pytest.raises(OAuthStateInvalid):
        await flow.consume_state(token, expected_provider="slack")


@pytest.mark.asyncio
async def test_provider_mismatch_still_consumes_state(
    flow: OAuthFlow, redis: FakeRedis
) -> None:
    """Even a rejected consume burns the token — otherwise a stolen
    state token could be probed for which provider it belongs to."""
    token = await flow.create_state(user_tid=1, provider="gdrive")
    with pytest.raises(OAuthStateInvalid):
        await flow.consume_state(token, expected_provider="slack")
    # Second attempt — even with the correct provider — must fail
    # because the row has already been deleted.
    with pytest.raises(OAuthStateExpired):
        await flow.consume_state(token, expected_provider="gdrive")


# ----------------------------- peek + ttl ----------------------------------


@pytest.mark.asyncio
async def test_peek_state_is_non_destructive(flow: OAuthFlow) -> None:
    token = await flow.create_state(user_tid=5, provider="github")
    peeked = await flow.peek_state(token)
    assert peeked is not None
    assert peeked.user_tid == 5
    # Subsequent consume still works.
    record = await flow.consume_state(token)
    assert record.user_tid == 5


@pytest.mark.asyncio
async def test_peek_missing(flow: OAuthFlow) -> None:
    assert await flow.peek_state("nonexistent") is None
    assert await flow.peek_state("") is None


@pytest.mark.asyncio
async def test_time_left_returns_seconds(flow: OAuthFlow) -> None:
    token = await flow.create_state(user_tid=1, provider="gdrive")
    remaining = await flow.time_left(token)
    assert remaining is not None
    # FakeRedis TTL uses time.monotonic; just assert non-zero.
    assert remaining.total_seconds() > 0


# ----------------------------- corruption ----------------------------------


@pytest.mark.asyncio
async def test_consume_state_corrupted_payload(
    flow: OAuthFlow, redis: FakeRedis
) -> None:
    # Inject a bad payload under a known token.
    await redis.set(STATE_KEY_PREFIX + "bad", "not-json{{{", ex=600)
    with pytest.raises(OAuthStateInvalid):
        await flow.consume_state("bad")
