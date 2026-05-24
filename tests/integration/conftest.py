"""Integration-test fixtures.

Integration tests talk to the live stack (LiteLLM proxy at :4000, vLLM services,
Alex2 llama.cpp). They are opt-in: run with `pytest -m integration` or
`RUN_INTEGRATION=1 pytest`. CI skips them by default — they need the GPU stack
up and a master key.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest


def _read_master_key() -> str:
    """Read LITELLM_MASTER_KEY from repo-root .env.

    .env is checked FIRST intentionally — other conftests in the project set
    LITELLM_MASTER_KEY=test-master-key during collection for their own mock
    tests; using the env-var path would pick up that fake value and hit the
    live proxy with 401.
    """
    env_path = Path(__file__).parent.parent.parent / ".env"
    if env_path.exists():
        for line in env_path.read_text().splitlines():
            if line.startswith("LITELLM_MASTER_KEY="):
                key = line.split("=", 1)[1].strip()
                if key:
                    return key
    # Fallback: live env var (useful if CI injects it without a .env file).
    return os.environ.get("LITELLM_MASTER_KEY", "")


def pytest_collection_modifyitems(config, items):
    """Skip integration tests unless RUN_INTEGRATION=1 or -m integration is explicit."""
    if os.environ.get("RUN_INTEGRATION"):
        return
    if "integration" in (config.option.markexpr or ""):
        return
    skip_mark = pytest.mark.skip(
        reason="Integration test — set RUN_INTEGRATION=1 or run `pytest -m integration`"
    )
    for item in items:
        if "integration" in item.keywords:
            item.add_marker(skip_mark)


def pytest_configure(config):
    """Disable HTTP proxy for integration tests — the live stack is local."""
    if os.environ.get("RUN_INTEGRATION") or "integration" in (config.option.markexpr or ""):
        os.environ.setdefault("NO_PROXY", "*")
        os.environ.setdefault("no_proxy", "*")


@pytest.fixture(scope="session")
def master_key() -> str:
    key = _read_master_key()
    if not key:
        pytest.skip("LITELLM_MASTER_KEY not available")
    return key


@pytest.fixture(scope="session")
def litellm_base_url() -> str:
    return os.environ.get("LITELLM_BASE_URL", "http://localhost:4000")


@pytest.fixture(scope="session")
def alex2_chat_url() -> str:
    return os.environ.get("ALEX2_CHAT_URL", "http://10.200.0.2:8003")
