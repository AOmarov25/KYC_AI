"""Tests for ZeroClaw service layer (DB + orchestration coordination)."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from kycai.crypto.tokens import generate_key
from kycai.zeroclaw.service import ZeroClawService


@pytest.fixture
def encryption_key() -> bytes:
    return generate_key()


@pytest.fixture
def mock_orch() -> MagicMock:
    orch = MagicMock()
    orch.create.return_value = "container-abc123"
    orch.get_status.return_value = "running"
    return orch


@pytest.fixture
def service(mock_orch, encryption_key) -> ZeroClawService:
    return ZeroClawService(
        orchestrator=mock_orch,
        encryption_key=encryption_key,
        litellm_master_key="sk-kus-master-key",
    )


@pytest.mark.asyncio
async def test_provision_creates_container(service, mock_orch) -> None:
    result = await service.provision(
        user_tid=12345,
        bot_token="123456:AABB",
        bot_username="test_bot",
    )
    assert result["container_id"] == "container-abc123"
    assert result["status"] == "running"
    mock_orch.create.assert_called_once()


@pytest.mark.asyncio
async def test_provision_encrypts_token(service, encryption_key) -> None:
    result = await service.provision(
        user_tid=12345,
        bot_token="123456:AABB",
        bot_username="test_bot",
    )
    encrypted = result["token_enc"]
    assert isinstance(encrypted, bytes)
    from kycai.crypto.tokens import decrypt_token

    assert decrypt_token(encrypted, encryption_key) == "123456:AABB"


@pytest.mark.asyncio
async def test_deprovision_removes_container(service, mock_orch) -> None:
    await service.deprovision("container-abc123")
    mock_orch.remove.assert_called_once_with("container-abc123")


@pytest.mark.asyncio
async def test_get_status_returns_docker_status(service, mock_orch) -> None:
    status = await service.get_instance_status("container-abc123")
    assert status == "running"
