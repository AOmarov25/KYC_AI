"""Tests for ZeroClaw Docker container orchestrator."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from kycai.zeroclaw.orchestrator import ContainerOrchestrator


@pytest.fixture
def mock_docker():
    with patch("docker.from_env") as mock:
        client = MagicMock()
        mock.return_value = client
        yield client


@pytest.fixture
def orch(mock_docker) -> ContainerOrchestrator:
    return ContainerOrchestrator(
        image="ghcr.io/zeroclaw-labs/zeroclaw:latest",
        network="kus-internal",
        litellm_url="http://litellm-proxy:4000/v1",
        mem_limit="256m",
        cpu_limit=0.25,
    )


def test_create_container(orch: ContainerOrchestrator, mock_docker) -> None:
    mock_container = MagicMock()
    mock_container.id = "abc123"
    mock_container.status = "running"
    mock_docker.containers.run.return_value = mock_container

    container_id = orch.create(
        user_tid=12345,
        bot_token="123:TOKEN",
        api_key="sk-user-key",
        model="kus-ai-24b",
    )
    assert container_id == "abc123"

    call_kwargs = mock_docker.containers.run.call_args
    env = call_kwargs.kwargs["environment"]
    assert env["TELEGRAM_BOT_TOKEN"] == "123:TOKEN"
    assert env["API_KEY"] == "sk-user-key"
    assert env["PROVIDER"] == "custom:http://litellm-proxy:4000/v1"
    assert call_kwargs.kwargs["name"] == "zeroclaw-12345"


def test_stop_container(orch: ContainerOrchestrator, mock_docker) -> None:
    mock_container = MagicMock()
    mock_docker.containers.get.return_value = mock_container
    orch.stop("abc123")
    mock_container.stop.assert_called_once_with(timeout=10)


def test_start_container(orch: ContainerOrchestrator, mock_docker) -> None:
    mock_container = MagicMock()
    mock_docker.containers.get.return_value = mock_container
    orch.start("abc123")
    mock_container.start.assert_called_once()


def test_remove_container(orch: ContainerOrchestrator, mock_docker) -> None:
    mock_container = MagicMock()
    mock_docker.containers.get.return_value = mock_container
    orch.remove("abc123")
    mock_container.remove.assert_called_once_with(force=True, v=True)


def test_get_status_running(orch: ContainerOrchestrator, mock_docker) -> None:
    mock_container = MagicMock()
    mock_container.status = "running"
    mock_docker.containers.get.return_value = mock_container
    assert orch.get_status("abc123") == "running"


def test_get_status_not_found(orch: ContainerOrchestrator, mock_docker) -> None:
    import docker.errors

    mock_docker.containers.get.side_effect = docker.errors.NotFound("gone")
    assert orch.get_status("abc123") == "not_found"
