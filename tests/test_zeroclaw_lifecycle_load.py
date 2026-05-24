"""Load-like lifecycle checks for ZeroClaw service transitions."""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest

from kycai.crypto.tokens import generate_key
from kycai.zeroclaw.service import ZeroClawService


@pytest.mark.asyncio
async def test_concurrent_start_stop_is_idempotent_enough() -> None:
    orch = MagicMock()
    svc = ZeroClawService(
        orchestrator=orch,
        encryption_key=generate_key(),
        litellm_master_key="master",
        session_factory=None,
    )

    async def _start_stop() -> None:
        await svc.start_instance("c1")
        await svc.stop_instance("c1")

    await asyncio.gather(*[_start_stop() for _ in range(50)])

    # Under concurrent calls the service should never crash and consistently invoke orchestration.
    assert orch.start.call_count == 50
    assert orch.stop.call_count == 50


@pytest.mark.asyncio
async def test_repeated_deprovision_is_idempotent_for_service_layer() -> None:
    orch = MagicMock()
    svc = ZeroClawService(
        orchestrator=orch,
        encryption_key=generate_key(),
        litellm_master_key="master",
        session_factory=None,
    )

    await asyncio.gather(*[svc.deprovision("c1") for _ in range(20)])
    assert orch.remove.call_count == 20
