"""Recovery-oriented tests for ZeroClaw service under dependency failures."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from kycai.crypto.tokens import generate_key
from kycai.zeroclaw.service import ZeroClawService


@pytest.mark.asyncio
async def test_provision_continues_when_secret_store_is_unavailable() -> None:
    orch = MagicMock()
    orch.create.return_value = "container-1"
    secret_store = MagicMock()
    secret_store.put.side_effect = RuntimeError("vault down")

    svc = ZeroClawService(
        orchestrator=orch,
        encryption_key=generate_key(),
        litellm_master_key="master",
        secret_store=secret_store,
        session_factory=None,
    )

    out = await svc.provision(user_tid=100, bot_token="123:ABC", bot_username="zc_bot")

    assert out["container_id"] == "container-1"
    assert out["status"] == "running"
    orch.create.assert_called_once()
    secret_store.put.assert_called_once()


@pytest.mark.asyncio
async def test_stop_and_deprovision_continue_when_db_status_update_fails(monkeypatch) -> None:
    orch = MagicMock()
    svc = ZeroClawService(
        orchestrator=orch,
        encryption_key=generate_key(),
        litellm_master_key="master",
        session_factory=None,
    )

    monkeypatch.setattr(
        svc, "_update_instance_status", AsyncMock(side_effect=RuntimeError("db down"))
    )

    await svc.stop_instance("c1")
    await svc.deprovision("c1")

    orch.stop.assert_called_once_with("c1")
    orch.remove.assert_called_once_with("c1")
