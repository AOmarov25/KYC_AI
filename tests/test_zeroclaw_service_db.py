"""Tests for ZeroClawService DB-backed behaviour."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kycai.crypto.tokens import generate_key
from kycai.zeroclaw.service import ZeroClawService


class FakeSessionFactory:
    def __init__(self, session):
        self._session = session

    def __call__(self):
        return self

    async def __aenter__(self):
        return self._session

    async def __aexit__(self, *_):
        return None


@pytest.mark.asyncio
async def test_list_instances_prefers_db_records() -> None:
    orch = MagicMock()
    # if DB path works, Docker list must not be used
    orch._client.containers.list = MagicMock(side_effect=AssertionError("docker fallback used"))

    row = SimpleNamespace(container_id="cont-1", bot_username="bot_a", status="running")
    scalars = MagicMock()
    scalars.all.return_value = [row]
    result = MagicMock()
    result.scalars.return_value = scalars

    session = AsyncMock()
    session.execute = AsyncMock(return_value=result)
    sf = FakeSessionFactory(session)

    svc = ZeroClawService(
        orchestrator=orch,
        encryption_key=generate_key(),
        litellm_master_key="master",
        session_factory=sf,
    )

    items = await svc.list_instances(123)
    assert items == [{"container_id": "cont-1", "name": "bot_a", "status": "running"}]


@pytest.mark.asyncio
async def test_provision_writes_db_record_when_session_factory_present(monkeypatch) -> None:
    orch = MagicMock()
    orch.create.return_value = "container-1"

    session = AsyncMock()
    session.add = MagicMock()
    session.commit = AsyncMock()
    execute_result = MagicMock()
    execute_result.scalar_one_or_none.return_value = None
    session.execute = AsyncMock(return_value=execute_result)
    sf = FakeSessionFactory(session)

    svc = ZeroClawService(
        orchestrator=orch,
        encryption_key=generate_key(),
        litellm_master_key="master",
        session_factory=sf,
    )

    fake_user = SimpleNamespace(id="user-uuid")
    monkeypatch.setattr(svc, "_get_or_create_user", AsyncMock(return_value=fake_user))

    out = await svc.provision(user_tid=321, bot_token="111:ABC", bot_username="my_bot")

    assert out["container_id"] == "container-1"
    assert out["status"] == "running"
    assert session.add.called
    session.commit.assert_awaited()
