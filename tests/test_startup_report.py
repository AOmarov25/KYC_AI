from __future__ import annotations

import pytest
from tests.jwt_utils import make_test_jwt


@pytest.mark.asyncio
async def test_startup_report_disabled_by_default(client) -> None:
    resp = await client.get("/internal/startup-report")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_startup_report_enabled_requires_auth(client_factory) -> None:
    async with client_factory({"INTERNAL_STARTUP_REPORT_ENABLED": "true"}) as c:
        unauthorized = await c.get("/internal/startup-report")
        assert unauthorized.status_code == 401

        token_without_scope = make_test_jwt(
            secret="test-jwt-secret", tid=123, scope="zeroclaw:read"
        )
        forbidden = await c.get(
            "/internal/startup-report",
            headers={"Authorization": f"Bearer {token_without_scope}"},
        )
        assert forbidden.status_code == 403

        token = make_test_jwt(secret="test-jwt-secret", tid=123, scope="ops:read")
        authorized = await c.get(
            "/internal/startup-report",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert authorized.status_code == 200


@pytest.mark.asyncio
async def test_startup_report_rate_limit(client_factory) -> None:
    async with client_factory(
        {
            "INTERNAL_STARTUP_REPORT_ENABLED": "true",
            "INTERNAL_STARTUP_REPORT_RATE_LIMIT_RPM": "1",
        }
    ) as c:
        token = make_test_jwt(secret="test-jwt-secret", tid=123, scope="ops:read")
        headers = {"Authorization": f"Bearer {token}"}

        first = await c.get("/internal/startup-report", headers=headers)
        second = await c.get("/internal/startup-report", headers=headers)

        assert first.status_code == 200
        assert second.status_code == 429
