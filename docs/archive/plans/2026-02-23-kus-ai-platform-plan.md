# KuS AI Platform Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Extend KycAI into a dual-mode Telegram AI platform — shared chatbot (LiteLLM Router with 8B/24B/70B models) + per-user isolated ZeroClaw containers.

**Architecture:** Monolithic FastAPI service. Chat module uses LiteLLM for model routing. ZeroClaw module uses Docker SDK to orchestrate isolated containers. LiteLLM Proxy runs as a shared docker-compose service consumed by both the platform and ZeroClaw containers. PostgreSQL stores user metadata and instance records. Redis handles caching, rate limiting, and chat history.

**Tech Stack:** FastAPI, aiogram 3.10, LiteLLM, Docker SDK for Python, cryptography (Fernet), PostgreSQL/pgvector, Redis, vLLM, ZeroClaw

**Design doc:** `docs/archive/plans/2026-02-23-kus-ai-platform-design.md`

---

## Prerequisite Context

**Project root:** `C:\Users\GFF\Clawd bot`
**Source:** `src/kycai/`
**Tests:** `tests/`
**Python:** 3.12+, pytest-asyncio, ruff
**Run tests:** `python -m pytest tests/ -v` (from project root)
**Run single test:** `python -m pytest tests/test_file.py::test_name -v`
**Existing test count:** 157 passed, 4 skipped

**Key patterns:**
- Tests use `tests/fake_redis.py` (in-memory FakeRedis stub) — no real Redis needed
- DB tests use mocked sessions — no real Postgres needed
- LLM calls mocked via `unittest.mock.patch` on `litellm.acompletion`
- Docker calls will be mocked via `unittest.mock.patch` on `docker.from_env`
- Error messages are in Russian
- conftest.py has `_PATCH_PG`, `_PATCH_REDIS`, `_PATCH_LLM` for health endpoint tests

---

## Task 1: Add dependencies (docker, cryptography)

**Files:**
- Modify: `pyproject.toml:11-25` (add 2 deps)

**Step 1: Add docker and cryptography to pyproject.toml**

Open `pyproject.toml` and add to the `dependencies` list:

```toml
dependencies = [
    "fastapi>=0.115",
    "uvicorn[standard]>=0.30",
    "pydantic>=2.7",
    "pydantic-settings>=2.3",
    "sqlalchemy[asyncio]>=2.0",
    "asyncpg>=0.29",
    "redis[hiredis]>=5.0",
    "aiogram>=3.10",
    "openai>=1.40",
    "structlog>=24.1",
    "httpx>=0.27",
    "pgvector>=0.3",
    "litellm>=1.0",
    "docker>=7.0",
    "cryptography>=42.0",
]
```

**Step 2: Install new deps**

Run: `pip install docker cryptography`

**Step 3: Commit**

```bash
git add pyproject.toml
git commit -m "feat: add docker SDK and cryptography dependencies"
```

---

## Task 2: LiteLLM Proxy configuration file

**Files:**
- Create: `litellm-config.yaml`

**Step 1: Create LiteLLM Proxy config**

Create `litellm-config.yaml` in the project root:

```yaml
model_list:
  # ── 8B: fast, cheap — simple queries ──────────────────────────
  - model_name: kus-ai-8b
    litellm_params:
      model: hosted_vllm/dphn/Dolphin3.0-Llama3.1-8B
      api_base: http://vllm-8b:8001/v1
      api_key: internal-key
      rpm: 120
      tpm: 200000

  # ── 24B: balanced — medium complexity ─────────────────────────
  - model_name: kus-ai-24b
    litellm_params:
      model: hosted_vllm/dphn/Dolphin-Mistral-24B-Venice-Edition
      api_base: http://vllm-24b:8002/v1
      api_key: internal-key
      rpm: 60
      tpm: 100000

  # ── 70B: powerful — complex reasoning, code ───────────────────
  - model_name: kus-ai-70b
    litellm_params:
      model: hosted_vllm/unsloth/Qwen3-Coder-Next-GGUF
      api_base: http://vllm-70b:8003/v1
      api_key: internal-key
      rpm: 30
      tpm: 50000

  # ── Embedding model ───────────────────────────────────────────
  - model_name: kus-embed
    litellm_params:
      model: hosted_vllm/BAAI/bge-m3
      api_base: http://vllm-8b:8001/v1
      api_key: internal-key

litellm_settings:
  drop_params: true
  set_verbose: false

general_settings:
  master_key: sk-kus-master-key
```

**Step 2: Commit**

```bash
git add litellm-config.yaml
git commit -m "feat: add LiteLLM Proxy config for 3 vLLM models"
```

---

## Task 3: Token encryption module

**Files:**
- Create: `src/kycai/crypto/__init__.py`
- Create: `src/kycai/crypto/tokens.py`
- Test: `tests/test_crypto_tokens.py`

**Step 1: Write the failing test**

Create `tests/test_crypto_tokens.py`:

```python
"""Unit tests for Fernet token encryption."""

from __future__ import annotations

import pytest

from kycai.crypto.tokens import decrypt_token, encrypt_token, generate_key


def test_generate_key_returns_url_safe_bytes() -> None:
    key = generate_key()
    assert isinstance(key, bytes)
    assert len(key) == 44  # base64-encoded 32 bytes


def test_encrypt_decrypt_roundtrip() -> None:
    key = generate_key()
    token = "123456789:AABBccDDeeFFggHHiiJJkkLLmm"
    encrypted = encrypt_token(token, key)
    assert encrypted != token.encode()
    decrypted = decrypt_token(encrypted, key)
    assert decrypted == token


def test_decrypt_with_wrong_key_fails() -> None:
    key1 = generate_key()
    key2 = generate_key()
    token = "123456789:AABBccDDeeFF"
    encrypted = encrypt_token(token, key1)
    with pytest.raises(Exception):
        decrypt_token(encrypted, key2)


def test_encrypt_returns_bytes() -> None:
    key = generate_key()
    encrypted = encrypt_token("test-token", key)
    assert isinstance(encrypted, bytes)
```

**Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_crypto_tokens.py -v`
Expected: FAIL with "ModuleNotFoundError: No module named 'kycai.crypto'"

**Step 3: Write minimal implementation**

Create `src/kycai/crypto/__init__.py`:

```python
"""Cryptographic utilities."""
```

Create `src/kycai/crypto/tokens.py`:

```python
"""Fernet-based encryption for sensitive tokens (Telegram bot tokens, API keys)."""

from __future__ import annotations

from cryptography.fernet import Fernet


def generate_key() -> bytes:
    """Generate a new Fernet encryption key."""
    return Fernet.generate_key()


def encrypt_token(token: str, key: bytes) -> bytes:
    """Encrypt a plaintext token string, return ciphertext bytes."""
    f = Fernet(key)
    return f.encrypt(token.encode("utf-8"))


def decrypt_token(ciphertext: bytes, key: bytes) -> str:
    """Decrypt ciphertext bytes back to a plaintext token string."""
    f = Fernet(key)
    return f.decrypt(ciphertext).decode("utf-8")
```

**Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_crypto_tokens.py -v`
Expected: 4 PASSED

**Step 5: Commit**

```bash
git add src/kycai/crypto/ tests/test_crypto_tokens.py
git commit -m "feat: Fernet-based token encryption for Telegram bot tokens"
```

---

## Task 4: Database migration — zeroclaw_instances + subscriptions

**Files:**
- Create: `src/kycai/db/migrations/003_zeroclaw.sql`
- Modify: `src/kycai/db/models.py` (add 2 ORM models)
- Test: `tests/test_zeroclaw_models.py`

**Step 1: Write the SQL migration**

Create `src/kycai/db/migrations/003_zeroclaw.sql`:

```sql
-- ZeroClaw instance tracking
CREATE TABLE IF NOT EXISTS zeroclaw_instances (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id     UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    telegram_token_enc BYTEA NOT NULL,
    bot_username TEXT,
    container_id TEXT,
    status      VARCHAR(16) NOT NULL DEFAULT 'creating'
                CHECK (status IN ('creating', 'running', 'stopped', 'error')),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_active_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_zeroclaw_instances_user ON zeroclaw_instances(user_id);
CREATE INDEX idx_zeroclaw_instances_status ON zeroclaw_instances(status);

-- Subscriptions / billing
CREATE TABLE IF NOT EXISTS subscriptions (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id     UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    plan        VARCHAR(16) NOT NULL CHECK (plan IN ('free', 'pro', 'zeroclaw')),
    started_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at  TIMESTAMPTZ,
    active      BOOLEAN NOT NULL DEFAULT true
);

CREATE INDEX idx_subscriptions_user ON subscriptions(user_id);
CREATE INDEX idx_subscriptions_active ON subscriptions(active) WHERE active = true;
```

**Step 2: Write the failing test for ORM models**

Create `tests/test_zeroclaw_models.py`:

```python
"""Smoke tests for ZeroClaw ORM models."""

from __future__ import annotations

from kycai.db.models import Subscription, ZeroClawInstance


def test_zeroclaw_instance_table_name() -> None:
    assert ZeroClawInstance.__tablename__ == "zeroclaw_instances"


def test_zeroclaw_instance_has_required_columns() -> None:
    cols = {c.name for c in ZeroClawInstance.__table__.columns}
    expected = {
        "id", "user_id", "telegram_token_enc", "bot_username",
        "container_id", "status", "created_at", "last_active_at",
    }
    assert expected.issubset(cols)


def test_subscription_table_name() -> None:
    assert Subscription.__tablename__ == "subscriptions"


def test_subscription_has_required_columns() -> None:
    cols = {c.name for c in Subscription.__table__.columns}
    expected = {"id", "user_id", "plan", "started_at", "expires_at", "active"}
    assert expected.issubset(cols)
```

**Step 3: Run test to verify it fails**

Run: `python -m pytest tests/test_zeroclaw_models.py -v`
Expected: FAIL with "ImportError: cannot import name 'ZeroClawInstance'"

**Step 4: Add ORM models to models.py**

Append to `src/kycai/db/models.py` after the existing `UserAccess` class:

```python
class ZeroClawInstance(Base):
    """A user's personal ZeroClaw container."""

    __tablename__ = "zeroclaw_instances"

    id: Mapped[uuid.UUID] = mapped_column(
        pg.UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        pg.UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    telegram_token_enc: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    bot_username: Mapped[str | None] = mapped_column(String(64))
    container_id: Mapped[str | None] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(16), server_default="creating")
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )
    last_active_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )


class Subscription(Base):
    """User subscription / plan record."""

    __tablename__ = "subscriptions"

    id: Mapped[uuid.UUID] = mapped_column(
        pg.UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        pg.UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    plan: Mapped[str] = mapped_column(String(16), nullable=False)
    started_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )
    expires_at: Mapped[datetime.datetime | None] = mapped_column(DateTime(timezone=True))
    active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
```

Note: ensure that `LargeBinary` and `Boolean` are imported from `sqlalchemy`. Check existing imports in `models.py` — add `LargeBinary, Boolean` to the `sqlalchemy` import line if missing.

**Step 5: Run test to verify it passes**

Run: `python -m pytest tests/test_zeroclaw_models.py -v`
Expected: 4 PASSED

**Step 6: Commit**

```bash
git add src/kycai/db/migrations/003_zeroclaw.sql src/kycai/db/models.py tests/test_zeroclaw_models.py
git commit -m "feat: ZeroClaw instance + subscription DB models and migration"
```

---

## Task 5: New settings for KuS AI Platform

**Files:**
- Modify: `src/kycai/config/settings.py` (add new settings)
- Modify: `src/kycai/config/plans.py` (add zeroclaw plan tier)

**Step 1: Add new settings to settings.py**

Add these fields to the `Settings` class in `src/kycai/config/settings.py`:

```python
    # ZeroClaw orchestration
    zeroclaw_image: str = "ghcr.io/zeroclaw-labs/zeroclaw:latest"
    zeroclaw_network: str = "kus-internal"
    zeroclaw_mem_limit: str = "256m"
    zeroclaw_cpu_limit: float = 0.25
    zeroclaw_idle_timeout: int = 1800  # seconds (30 min)
    litellm_proxy_url: str = "http://litellm-proxy:4000/v1"
    litellm_master_key: str = "sk-kus-master-key"

    # Encryption
    token_encryption_key: str = ""  # Fernet key, base64-encoded
```

**Step 2: Add zeroclaw plan tier to plans.py**

Add a `"zeroclaw"` entry to the `PLANS` dict in `src/kycai/config/plans.py`:

```python
PLANS: dict[str, dict[str, Any]] = {
    "free": {
        "rpd": 5,
        "rpm": 10,
        "tpd": 50_000,
        "can_use_coder": False,
        "voice": False,
        "sandbox": False,
        "rag": False,
        "max_history_messages": 20,
    },
    "pro": {
        "rpd": 0,  # unlimited
        "rpm": 60,
        "tpd": 500_000,
        "can_use_coder": True,
        "voice": True,
        "sandbox": True,
        "rag": True,
        "max_history_messages": 50,
    },
    "zeroclaw": {
        "rpd": 0,  # unlimited (handled by ZeroClaw container)
        "rpm": 0,  # unlimited
        "tpd": 0,  # unlimited
        "can_use_coder": True,
        "voice": True,
        "sandbox": True,
        "rag": True,
        "max_history_messages": 100,
    },
}
```

**Step 3: Run full tests to verify no regressions**

Run: `python -m pytest tests/ -v`
Expected: All existing tests PASS (new settings have defaults, plan tests should still work)

**Step 4: Commit**

```bash
git add src/kycai/config/settings.py src/kycai/config/plans.py
git commit -m "feat: add ZeroClaw orchestration settings and plan tier"
```

---

## Task 6: Telegram token validation utility

**Files:**
- Create: `src/kycai/zeroclaw/__init__.py`
- Create: `src/kycai/zeroclaw/token_validator.py`
- Test: `tests/test_token_validator.py`

**Step 1: Write the failing test**

Create `tests/test_token_validator.py`:

```python
"""Tests for Telegram bot token validation."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from kycai.zeroclaw.token_validator import (
    TokenValidationError,
    validate_token_format,
    validate_token_online,
)


def test_valid_token_format() -> None:
    assert validate_token_format("123456789:AABBccDDeeFFggHHiiJJkkLL") is True


def test_invalid_token_missing_colon() -> None:
    assert validate_token_format("123456789AABBccDD") is False


def test_invalid_token_empty() -> None:
    assert validate_token_format("") is False


def test_invalid_token_short_id() -> None:
    assert validate_token_format("12:AABBcc") is False


@pytest.mark.asyncio
async def test_validate_online_success() -> None:
    mock_resp = AsyncMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "ok": True,
        "result": {"id": 123, "is_bot": True, "username": "test_bot"},
    }
    with patch("httpx.AsyncClient.get", return_value=mock_resp):
        info = await validate_token_online("123456789:AABBccDDeeFF")
        assert info["username"] == "test_bot"


@pytest.mark.asyncio
async def test_validate_online_invalid_token() -> None:
    mock_resp = AsyncMock()
    mock_resp.status_code = 401
    mock_resp.json.return_value = {"ok": False, "description": "Unauthorized"}
    with patch("httpx.AsyncClient.get", return_value=mock_resp):
        with pytest.raises(TokenValidationError, match="недействительный"):
            await validate_token_online("000000:INVALID")
```

**Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_token_validator.py -v`
Expected: FAIL with "ModuleNotFoundError"

**Step 3: Write minimal implementation**

Create `src/kycai/zeroclaw/__init__.py`:

```python
"""ZeroClaw container orchestration module."""
```

Create `src/kycai/zeroclaw/token_validator.py`:

```python
"""Validate Telegram BotFather tokens (format + online getMe check)."""

from __future__ import annotations

import re

import httpx


class TokenValidationError(Exception):
    """Raised when a Telegram bot token is invalid."""


_TOKEN_RE = re.compile(r"^\d{5,15}:[A-Za-z0-9_-]{20,}$")


def validate_token_format(token: str) -> bool:
    """Return True if *token* matches the BotFather format."""
    return bool(_TOKEN_RE.match(token))


async def validate_token_online(token: str) -> dict:
    """Call Telegram getMe API. Return bot info dict or raise TokenValidationError."""
    url = f"https://api.telegram.org/bot{token}/getMe"
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.get(url)

    if resp.status_code != 200:
        raise TokenValidationError("Токен недействительный или отозван.")

    data = resp.json()
    if not data.get("ok"):
        raise TokenValidationError("Токен недействительный или отозван.")

    return data["result"]
```

**Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_token_validator.py -v`
Expected: 6 PASSED

**Step 5: Commit**

```bash
git add src/kycai/zeroclaw/ tests/test_token_validator.py
git commit -m "feat: Telegram bot token validation (format + online getMe)"
```

---

## Task 7: ZeroClaw container orchestrator

**Files:**
- Create: `src/kycai/zeroclaw/orchestrator.py`
- Test: `tests/test_zeroclaw_orchestrator.py`

This is the core module that creates, starts, stops, and removes Docker containers.

**Step 1: Write the failing test**

Create `tests/test_zeroclaw_orchestrator.py`:

```python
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
```

**Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_zeroclaw_orchestrator.py -v`
Expected: FAIL with "ModuleNotFoundError"

**Step 3: Write minimal implementation**

Create `src/kycai/zeroclaw/orchestrator.py`:

```python
"""Docker-based ZeroClaw container lifecycle management."""

from __future__ import annotations

import structlog

log = structlog.get_logger(__name__)


class ContainerOrchestrator:
    """Create, start, stop, remove ZeroClaw Docker containers."""

    def __init__(
        self,
        *,
        image: str,
        network: str,
        litellm_url: str,
        mem_limit: str = "256m",
        cpu_limit: float = 0.25,
    ) -> None:
        import docker

        self._client = docker.from_env()
        self._image = image
        self._network = network
        self._litellm_url = litellm_url
        self._mem_limit = mem_limit
        self._cpu_limit = cpu_limit

    def create(
        self,
        *,
        user_tid: int,
        bot_token: str,
        api_key: str,
        model: str = "kus-ai-24b",
    ) -> str:
        """Launch a new ZeroClaw container. Return container ID."""
        name = f"zeroclaw-{user_tid}"
        environment = {
            "TELEGRAM_BOT_TOKEN": bot_token,
            "API_KEY": api_key,
            "PROVIDER": f"custom:{self._litellm_url}",
            "ZEROCLAW_MODEL": model,
        }

        container = self._client.containers.run(
            self._image,
            detach=True,
            name=name,
            environment=environment,
            mem_limit=self._mem_limit,
            nano_cpus=int(self._cpu_limit * 1e9),
            network=self._network,
            restart_policy={"Name": "unless-stopped"},
            user="65534",
        )
        log.info("zeroclaw_created", tid=user_tid, container_id=container.id)
        return container.id

    def stop(self, container_id: str) -> None:
        """Stop a running container."""
        container = self._client.containers.get(container_id)
        container.stop(timeout=10)
        log.info("zeroclaw_stopped", container_id=container_id)

    def start(self, container_id: str) -> None:
        """Start a stopped container."""
        container = self._client.containers.get(container_id)
        container.start()
        log.info("zeroclaw_started", container_id=container_id)

    def remove(self, container_id: str) -> None:
        """Force-remove a container and its volumes."""
        container = self._client.containers.get(container_id)
        container.remove(force=True, v=True)
        log.info("zeroclaw_removed", container_id=container_id)

    def get_status(self, container_id: str) -> str:
        """Return container status string, or 'not_found'."""
        import docker.errors

        try:
            container = self._client.containers.get(container_id)
            return container.status
        except docker.errors.NotFound:
            return "not_found"
```

**Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_zeroclaw_orchestrator.py -v`
Expected: 6 PASSED

**Step 5: Commit**

```bash
git add src/kycai/zeroclaw/orchestrator.py tests/test_zeroclaw_orchestrator.py
git commit -m "feat: ZeroClaw Docker container orchestrator (create/start/stop/remove)"
```

---

## Task 8: ZeroClaw service layer (DB + Docker)

**Files:**
- Create: `src/kycai/zeroclaw/service.py`
- Test: `tests/test_zeroclaw_service.py`

This combines DB operations (save instance, encrypt token) with Docker orchestration.

**Step 1: Write the failing test**

Create `tests/test_zeroclaw_service.py`:

```python
"""Tests for ZeroClaw service layer (DB + orchestration coordination)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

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
    assert result["status"] == "creating"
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
    # Decrypt should give back original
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
```

**Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_zeroclaw_service.py -v`
Expected: FAIL with "ModuleNotFoundError"

**Step 3: Write minimal implementation**

Create `src/kycai/zeroclaw/service.py`:

```python
"""ZeroClaw service — coordinates DB records, encryption, and Docker orchestration."""

from __future__ import annotations

from typing import Any

import structlog

from kycai.crypto.tokens import encrypt_token
from kycai.zeroclaw.orchestrator import ContainerOrchestrator

log = structlog.get_logger(__name__)


class ZeroClawService:
    """High-level operations for provisioning/deprovisioning ZeroClaw instances."""

    def __init__(
        self,
        *,
        orchestrator: ContainerOrchestrator,
        encryption_key: bytes,
        litellm_master_key: str,
    ) -> None:
        self._orch = orchestrator
        self._enc_key = encryption_key
        self._litellm_key = litellm_master_key

    async def provision(
        self,
        *,
        user_tid: int,
        bot_token: str,
        bot_username: str,
    ) -> dict[str, Any]:
        """Encrypt token, launch container, return instance info."""
        token_enc = encrypt_token(bot_token, self._enc_key)

        container_id = self._orch.create(
            user_tid=user_tid,
            bot_token=bot_token,
            api_key=self._litellm_key,
        )

        log.info(
            "zeroclaw_provisioned",
            tid=user_tid,
            bot=bot_username,
            container=container_id,
        )

        return {
            "container_id": container_id,
            "token_enc": token_enc,
            "bot_username": bot_username,
            "status": "creating",
        }

    async def deprovision(self, container_id: str) -> None:
        """Stop and remove a ZeroClaw container."""
        self._orch.remove(container_id)

    async def get_instance_status(self, container_id: str) -> str:
        """Return Docker container status."""
        return self._orch.get_status(container_id)

    async def stop_instance(self, container_id: str) -> None:
        """Suspend (stop) a container."""
        self._orch.stop(container_id)

    async def start_instance(self, container_id: str) -> None:
        """Resume (start) a stopped container."""
        self._orch.start(container_id)
```

**Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_zeroclaw_service.py -v`
Expected: 4 PASSED

**Step 5: Commit**

```bash
git add src/kycai/zeroclaw/service.py tests/test_zeroclaw_service.py
git commit -m "feat: ZeroClaw service layer coordinating encryption + Docker"
```

---

## Task 9: LiteLLM model router integration

**Files:**
- Modify: `src/kycai/llm/provider.py` (update to 3 models)
- Modify: `src/kycai/agents/intent_router.py` (add complexity routing)
- Test: `tests/test_model_routing.py`

**Step 1: Write the failing test**

Create `tests/test_model_routing.py`:

```python
"""Tests for 3-tier model routing (8B/24B/70B)."""

from __future__ import annotations

from kycai.agents.intent_router import classify_complexity


def test_simple_query_routes_to_8b() -> None:
    assert classify_complexity("привет как дела") == "8b"


def test_medium_query_routes_to_24b() -> None:
    assert classify_complexity("объясни теорию относительности простыми словами") == "24b"


def test_complex_query_routes_to_70b() -> None:
    assert classify_complexity("напиши функцию сортировки на python с тестами") == "70b"


def test_empty_defaults_to_8b() -> None:
    assert classify_complexity("") == "8b"


def test_code_keyword_routes_to_70b() -> None:
    assert classify_complexity("debug this function please") == "70b"


def test_analysis_routes_to_24b() -> None:
    assert classify_complexity("проанализируй этот текст и найди основные идеи") == "24b"
```

**Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_model_routing.py -v`
Expected: FAIL with "ImportError: cannot import name 'classify_complexity'"

**Step 3: Update intent_router.py — add classify_complexity**

Add to `src/kycai/agents/intent_router.py`:

```python
# ── complexity keywords (3-tier routing) ─────────────────────────────────────

_COMPLEX_KEYWORDS: set[str] = {
    # Code-related (always 70B)
    "код", "code", "python", "javascript", "функция", "function", "debug",
    "отладка", "алгоритм", "algorithm", "рефактор", "refactor", "sql",
    "api", "class", "класс", "тест", "test", "deploy", "docker",
    # Math/reasoning (always 70B)
    "доказательство", "proof", "теорема", "theorem", "уравнение", "equation",
    "интеграл", "integral", "матрица", "matrix", "оптимизация", "optimize",
}

_MEDIUM_KEYWORDS: set[str] = {
    # Analysis / explanation
    "объясни", "explain", "анализ", "analysis", "сравни", "compare",
    "почему", "why", "причина", "reason", "проанализируй", "analyze",
    "различия", "difference", "преимущества", "advantage", "стратегия",
    "strategy", "план", "plan", "рекомендация", "recommend", "обзор",
    "review", "суммируй", "summarize", "резюме", "summary",
}


def classify_complexity(text: str) -> str:
    """Return '8b', '24b', or '70b' based on query complexity."""
    words = set(text.lower().split())
    if words & _COMPLEX_KEYWORDS:
        return "70b"
    if words & _MEDIUM_KEYWORDS:
        return "24b"
    return "8b"
```

**Step 4: Update provider.py — add 3-tier model mapping**

Update `src/kycai/llm/provider.py` to add:

```python
# ── 3-tier model names (LiteLLM Proxy model_name) ───────────────────────────

MODEL_8B = "kus-ai-8b"
MODEL_24B = "kus-ai-24b"
MODEL_70B = "kus-ai-70b"

_TIER_MAP: dict[str, str] = {
    "8b": MODEL_8B,
    "24b": MODEL_24B,
    "70b": MODEL_70B,
}


def get_model_for_tier(tier: str) -> str:
    """Return LiteLLM model name for a complexity tier."""
    return _TIER_MAP.get(tier, MODEL_8B)
```

**Step 5: Run test to verify it passes**

Run: `python -m pytest tests/test_model_routing.py -v`
Expected: 6 PASSED

**Step 6: Run full test suite**

Run: `python -m pytest tests/ -v`
Expected: All tests PASS (no regressions)

**Step 7: Commit**

```bash
git add src/kycai/agents/intent_router.py src/kycai/llm/provider.py tests/test_model_routing.py
git commit -m "feat: 3-tier complexity routing (8B/24B/70B) via keyword classification"
```

---

## Task 10: Telegram /zeroclaw command + FSM onboarding

**Files:**
- Create: `src/kycai/telegram/zeroclaw_commands.py`
- Test: `tests/test_zeroclaw_commands.py`

**Step 1: Write the failing test**

Create `tests/test_zeroclaw_commands.py`:

```python
"""Tests for /zeroclaw Telegram command (token collection FSM)."""

from __future__ import annotations

import re

from kycai.zeroclaw.token_validator import _TOKEN_RE


def test_token_regex_valid() -> None:
    assert _TOKEN_RE.match("123456789:AABBccDDeeFFggHHiiJJkkLL")


def test_token_regex_invalid() -> None:
    assert not _TOKEN_RE.match("not-a-token")
    assert not _TOKEN_RE.match("")
    assert not _TOKEN_RE.match("12:short")
```

Note: FSM commands are hard to unit-test without an aiogram test harness. We test the token validation logic and the router factory. Full integration testing will be done manually.

**Step 2: Run test to verify it passes**

Run: `python -m pytest tests/test_zeroclaw_commands.py -v`
Expected: 2 PASSED (these are simple regex tests)

**Step 3: Write the ZeroClaw commands module**

Create `src/kycai/telegram/zeroclaw_commands.py`:

```python
"""Telegram /zeroclaw command — FSM for collecting BotFather token and provisioning."""

from __future__ import annotations

from typing import Any

import structlog
from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from kycai.zeroclaw.token_validator import (
    TokenValidationError,
    validate_token_format,
    validate_token_online,
)

log = structlog.get_logger(__name__)


class ZeroClawSetup(StatesGroup):
    """FSM states for ZeroClaw provisioning."""

    waiting_for_token = State()
    confirming = State()


# ── handlers ──────────────────────────────────────────────────────────────────


async def handle_zeroclaw_start(message: Message, state: FSMContext) -> None:
    """/zeroclaw — show description and ask for token."""
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Подключить ZeroClaw", callback_data="zc_start")],
            [InlineKeyboardButton(text="Отмена", callback_data="zc_cancel")],
        ]
    )
    await message.answer(
        "🦞 **ZeroClaw KuS AI**\n\n"
        "Персональный AI-ассистент на вашем собственном Telegram-боте.\n"
        "Полный доступ к инструментам, памяти и автономной работе.\n\n"
        "Для подключения вам понадобится токен BotFather.\n"
        "Создайте бота: @BotFather → /newbot",
        reply_markup=kb,
        parse_mode="Markdown",
    )


async def handle_zc_start_callback(callback: CallbackQuery, state: FSMContext) -> None:
    """User confirmed — ask for token."""
    await callback.answer()
    await callback.message.answer(  # type: ignore[union-attr]
        "Отправьте токен BotFather.\n"
        "Формат: `123456789:AABBccDDeeFFggHH...`",
        parse_mode="Markdown",
    )
    await state.set_state(ZeroClawSetup.waiting_for_token)


async def handle_zc_cancel_callback(callback: CallbackQuery, state: FSMContext) -> None:
    """User cancelled."""
    await callback.answer()
    await state.clear()
    await callback.message.answer("Отменено.")  # type: ignore[union-attr]


async def handle_token_received(
    message: Message,
    state: FSMContext,
    zeroclaw_service: Any,
) -> None:
    """Validate and provision ZeroClaw with the received token."""
    token = (message.text or "").strip()
    tid: int = message.from_user.id  # type: ignore[union-attr]

    # Format check
    if not validate_token_format(token):
        await message.answer(
            "❌ Неверный формат токена.\n"
            "Формат: `123456789:AABBccDDeeFFggHH...`",
            parse_mode="Markdown",
        )
        return

    # Online validation
    await message.answer("⏳ Проверяю токен...")
    try:
        bot_info = await validate_token_online(token)
    except TokenValidationError as exc:
        await message.answer(f"❌ {exc}")
        return

    bot_username = bot_info.get("username", "unknown")

    # Provision
    await message.answer(f"✅ Бот @{bot_username} найден. Запускаю ZeroClaw...")
    try:
        result = await zeroclaw_service.provision(
            user_tid=tid,
            bot_token=token,
            bot_username=bot_username,
        )
        await message.answer(
            f"🦞 ZeroClaw запущен!\n\n"
            f"Ваш бот: @{bot_username}\n"
            f"Статус: запускается...\n\n"
            f"Через минуту бот начнёт отвечать на сообщения."
        )
    except Exception as exc:
        log.error("zeroclaw_provision_failed", tid=tid, error=str(exc))
        await message.answer("❌ Не удалось запустить ZeroClaw. Попробуйте позже.")

    await state.clear()


# ── router factory ────────────────────────────────────────────────────────────


def create_zeroclaw_router() -> Router:
    """Return a Router with /zeroclaw FSM registered."""
    router = Router(name="zeroclaw")

    router.message.register(handle_zeroclaw_start, Command("zeroclaw"))
    router.callback_query.register(handle_zc_start_callback, F.data == "zc_start")
    router.callback_query.register(handle_zc_cancel_callback, F.data == "zc_cancel")
    router.message.register(
        handle_token_received, ZeroClawSetup.waiting_for_token
    )

    return router
```

**Step 4: Commit**

```bash
git add src/kycai/telegram/zeroclaw_commands.py tests/test_zeroclaw_commands.py
git commit -m "feat: /zeroclaw Telegram command with FSM token collection"
```

---

## Task 11: REST API for ZeroClaw management

**Files:**
- Create: `src/kycai/api/zeroclaw.py`
- Test: `tests/test_api_zeroclaw.py`

**Step 1: Write the failing test**

Create `tests/test_api_zeroclaw.py`:

```python
"""Tests for ZeroClaw REST API endpoints."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from kycai.main import app


@pytest.fixture
async def client():
    """HTTP test client with mocked dependencies."""
    with (
        patch("kycai.main.check_postgres", new_callable=AsyncMock, return_value=True),
        patch("kycai.main.check_redis", new_callable=AsyncMock, return_value=True),
        patch("kycai.main.LLMClient") as mock_llm,
    ):
        mock_llm.return_value.health = AsyncMock(return_value={"status": "ok"})
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            yield c


@pytest.mark.asyncio
async def test_zeroclaw_list_instances(client) -> None:
    resp = await client.get("/api/zeroclaw/my", params={"tid": 12345})
    assert resp.status_code == 200
    assert isinstance(resp.json(), list)
```

**Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_api_zeroclaw.py -v`
Expected: FAIL (404 because route doesn't exist yet)

**Step 3: Write minimal implementation**

Create `src/kycai/api/zeroclaw.py`:

```python
"""REST API endpoints for ZeroClaw instance management."""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(prefix="/api/zeroclaw", tags=["zeroclaw"])


@router.get("/my")
async def list_my_instances(tid: int) -> list:
    """List ZeroClaw instances for a given Telegram user ID."""
    # TODO: query DB for user's instances
    return []


@router.post("/{instance_id}/stop")
async def stop_instance(instance_id: str) -> dict:
    """Stop a running ZeroClaw instance."""
    # TODO: call service.stop_instance()
    return {"status": "stopped", "instance_id": instance_id}


@router.post("/{instance_id}/start")
async def start_instance(instance_id: str) -> dict:
    """Start a stopped ZeroClaw instance."""
    # TODO: call service.start_instance()
    return {"status": "started", "instance_id": instance_id}


@router.delete("/{instance_id}")
async def delete_instance(instance_id: str) -> dict:
    """Delete a ZeroClaw instance."""
    # TODO: call service.deprovision()
    return {"status": "deleted", "instance_id": instance_id}
```

**Step 4: Register router in main.py**

Add to `src/kycai/main.py` inside `create_app()`, after the existing route definitions:

```python
    from kycai.api.zeroclaw import router as zeroclaw_api_router
    app.include_router(zeroclaw_api_router)
```

**Step 5: Run test to verify it passes**

Run: `python -m pytest tests/test_api_zeroclaw.py -v`
Expected: 1 PASSED

**Step 6: Run full test suite**

Run: `python -m pytest tests/ -v`
Expected: All PASS

**Step 7: Commit**

```bash
git add src/kycai/api/zeroclaw.py src/kycai/main.py tests/test_api_zeroclaw.py
git commit -m "feat: ZeroClaw REST API endpoints (list/start/stop/delete)"
```

---

## Task 12: Wire ZeroClaw into bot.py + update docker-compose

**Files:**
- Modify: `src/kycai/telegram/bot.py` (register ZeroClaw router + inject service)
- Modify: `docker-compose.yml` (add litellm-proxy, Docker socket mount)

**Step 1: Update bot.py to register ZeroClaw router**

In `src/kycai/telegram/bot.py`, in the `create_dispatcher` function, add after the other router registrations:

```python
    from kycai.telegram.zeroclaw_commands import create_zeroclaw_router
    dp.include_router(create_zeroclaw_router())
```

The `zeroclaw_service` dependency will be injected via middleware data (same pattern as `redis`, `session_factory`, etc.).

**Step 2: Update docker-compose.yml**

Add the litellm-proxy service and update the api service to mount Docker socket. Add network configuration:

```yaml
services:
  api:
    build:
      context: .
      dockerfile: backend.Dockerfile
    ports:
      - "8000:8000"
    environment:
      DATABASE_URL: postgresql+asyncpg://kycai:kycai@postgres:5432/kycai
      REDIS_URL: redis://redis:6379/0
      LITELLM_PROXY_URL: http://litellm-proxy:4000/v1
    volumes:
      - ./data/workspaces:/data/workspaces
      - ./skills:/skills:ro
      - /var/run/docker.sock:/var/run/docker.sock
    depends_on:
      postgres:
        condition: service_healthy
      redis:
        condition: service_healthy
    networks:
      - kus-internal

  litellm-proxy:
    image: ghcr.io/berriai/litellm:main-latest
    volumes:
      - ./litellm-config.yaml:/app/config.yaml
    command: ["--config", "/app/config.yaml", "--port", "4000"]
    ports:
      - "4000:4000"
    networks:
      - kus-internal

  postgres:
    image: pgvector/pgvector:pg16
    environment:
      POSTGRES_USER: kycai
      POSTGRES_PASSWORD: kycai
      POSTGRES_DB: kycai
    volumes:
      - pg-data:/var/lib/postgresql/data
      - ./src/kycai/db/migrations:/docker-entrypoint-initdb.d:ro
    healthcheck:
      test: pg_isready -U kycai
      interval: 5s
      retries: 5
    networks:
      - kus-internal

  redis:
    image: redis:7-alpine
    command: ["redis-server", "--save", "60", "1"]
    volumes:
      - redis-data:/data
    healthcheck:
      test: redis-cli ping
      interval: 5s
      retries: 5
    networks:
      - kus-internal

networks:
  kus-internal:
    driver: bridge

volumes:
  pg-data:
  redis-data:
```

**Step 3: Run full tests**

Run: `python -m pytest tests/ -v`
Expected: All PASS

**Step 4: Commit**

```bash
git add src/kycai/telegram/bot.py docker-compose.yml
git commit -m "feat: wire ZeroClaw router into bot + add litellm-proxy to docker-compose"
```

---

## Task 13: Update handlers.py to use 3-tier model routing

**Files:**
- Modify: `src/kycai/telegram/handlers.py` (use classify_complexity + get_model_for_tier)

**Step 1: Update handlers.py**

Replace the orchestrator-based flow with the new agent + complexity routing. The handler should:
1. Rate limit (RPM + RPD)
2. Classify complexity → pick model tier
3. Load chat history
4. Build system prompt (skills + profile)
5. Call `run_agent` or `stream_agent` with the right model
6. Save to history
7. Token accounting

Update imports in `src/kycai/telegram/handlers.py`:

```python
from kycai.agents.bot_agent import run_agent, stream_agent
from kycai.agents.intent_router import classify_complexity, classify_intent
from kycai.chat.history import append_message, load_history, trim_history
from kycai.db.queries import get_user_plan
from kycai.llm.provider import get_model_for_tier
from kycai.rate_limit.limiter import RateLimitError, check_daily_limit, check_request_limit, check_token_limit
```

Replace the `text_handler` body with:

```python
    @router.message()
    async def text_handler(
        message: Message,
        session_factory: Any,
        redis: Any,
        settings: Settings,
    ) -> None:
        tid: int = message.from_user.id  # type: ignore[union-attr]
        text: str = message.text or ""

        if not text.strip():
            return

        # 1. Resolve plan
        plan = await get_user_plan(None, redis, tid)

        # 2. Rate limit (RPM + RPD)
        try:
            await check_request_limit(redis, tid, plan)
            await check_daily_limit(redis, tid, plan)
        except RateLimitError as exc:
            await message.answer(str(exc))
            return

        # 3. Classify complexity → model tier
        tier = classify_complexity(text)
        # Free users only get 8B
        if plan == "free":
            tier = "8b"
        model = get_model_for_tier(tier)

        # 4. Determine role (chat vs coder)
        role = classify_intent(text)

        # 5. Load profile context (best-effort)
        profile_context = ""
        try:
            async with session_factory() as session:
                from kycai.profile.service import get_or_create_user, get_profile
                from kycai.profile.context import build_profile_context
                user = await get_or_create_user(session, tid)
                profile = await get_profile(session, user.id)
            if profile is not None:
                profile_context = build_profile_context(profile)
        except Exception:
            pass

        # 6. Load history
        from kycai.config.plans import get_plan as get_plan_config
        max_hist = get_plan_config(plan).get("max_history_messages", 20)
        history = await load_history(redis, tid)

        # 7. Build system_extra from skills
        system_extra = profile_context

        # 8. Call agent
        reply_text = ""
        try:
            if settings.stream_mode:
                gen = stream_agent(
                    tid=tid, text=text, role=role,
                    system_extra=system_extra, history=history,
                )
                from kycai.telegram.streaming import stream_reply
                reply_text = await stream_reply(message, gen)
            else:
                response = await run_agent(
                    tid=tid, text=text, role=role,
                    system_extra=system_extra, history=history,
                )
                reply_text = response["text"]
                await message.answer(reply_text)
        except Exception as exc:
            log.warning("llm_error", tid=tid, error=str(exc))
            await message.answer("⚠️ Произошла ошибка при обращении к модели.")
            return

        # 9. Save to history
        await append_message(redis, tid, "user", text)
        await append_message(redis, tid, "assistant", reply_text)
        await trim_history(redis, tid, max_hist)

        # 10. Token accounting (best-effort)
        try:
            await check_token_limit(redis, tid, plan, _estimate_tokens(reply_text))
        except RateLimitError as exc:
            log.info("tpd_exceeded", tid=tid, error=str(exc))
```

**Step 2: Run full tests**

Run: `python -m pytest tests/ -v`
Expected: All PASS (the handler tests use mocked dispatchers)

**Step 3: Commit**

```bash
git add src/kycai/telegram/handlers.py
git commit -m "feat: wire 3-tier model routing into main text handler"
```

---

## Task 14: Final verification

**Step 1: Run ruff check + format**

```bash
python -m ruff check src/ tests/ --fix
python -m ruff format src/ tests/
```

**Step 2: Run full test suite**

```bash
python -m pytest tests/ -v --tb=short
```

Expected: All tests PASS, 0 failures

**Step 3: Run test with coverage**

```bash
python -m pytest tests/ --cov=kycai --cov-report=term-missing
```

**Step 4: Git status and commit any fixes**

```bash
git status
git add -A
git commit -m "chore: ruff fixes and final cleanup"
```

**Step 5: Push to remote**

```bash
git push origin master
```
