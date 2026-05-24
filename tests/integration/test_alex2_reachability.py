"""Integration: Alex2 llama.cpp chat is reachable via private link from Alex1.

Depends on: ssh alex2 auth + 10.200.0.0/30 private link up + kyc-llamacpp-chat
container running.
"""

from __future__ import annotations

import subprocess

import httpx
import pytest

pytestmark = pytest.mark.integration


def test_alex2_ssh_reachable():
    result = subprocess.run(
        ["ssh", "-o", "ConnectTimeout=5", "-o", "BatchMode=yes", "alex2", "hostname"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip(), "alex2 hostname empty"


def test_alex2_llamacpp_container_healthy():
    result = subprocess.run(
        [
            "ssh",
            "alex2",
            "docker",
            "inspect",
            "-f",
            "{{.State.Health.Status}}",
            "kyc-llamacpp-chat",
        ],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "healthy", f"got: {result.stdout!r}"


def test_alex2_chat_endpoint_returns_200(alex2_chat_url):
    with httpx.Client(trust_env=False, timeout=10.0) as client:
        resp = client.get(f"{alex2_chat_url}/health")
    assert resp.status_code == 200


def test_alex2_inference_works(alex2_chat_url):
    with httpx.Client(trust_env=False, timeout=60.0) as client:
        resp = client.post(
            f"{alex2_chat_url}/v1/chat/completions",
            headers={"Content-Type": "application/json"},
            json={
                "model": "kus-chat",
                "messages": [{"role": "user", "content": "hi"}],
                "max_tokens": 4,
            },
        )
    resp.raise_for_status()
    data = resp.json()
    assert data["choices"][0]["message"]
