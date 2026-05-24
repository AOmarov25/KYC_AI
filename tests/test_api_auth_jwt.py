from __future__ import annotations

import pytest

from tests.jwt_utils import make_test_jwt


@pytest.mark.asyncio
async def test_zeroclaw_requires_bearer(client) -> None:
    resp = await client.get("/api/zeroclaw/my")
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_zeroclaw_rejects_insufficient_scope(client) -> None:
    token = make_test_jwt(secret="test-jwt-secret", tid=12345, scope="profile:read")
    resp = await client.get("/api/zeroclaw/my", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_zeroclaw_rejects_missing_jti(client) -> None:
    token = make_test_jwt(secret="test-jwt-secret", tid=12345, jti="")
    resp = await client.get("/api/zeroclaw/my", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_zeroclaw_rejects_revoked_jti(client) -> None:
    token = make_test_jwt(secret="test-jwt-secret", tid=12345, jti="revoked-jti")
    app = client._transport.app  # type: ignore[attr-defined]
    await app.state.redis.set("auth:revoked-jti:revoked-jti", "1", ex=600)
    resp = await client.get("/api/zeroclaw/my", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401
