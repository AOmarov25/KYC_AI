# Phase 7C Autonomous Brief — Auto-Routing with bge-m3-zeroshot

**Version:** v1.0  
**Created:** 2026-04-21 post Phase 7B closure  
**Status:** Ready for Claude Code autonomous execution  
**Base SHA:** `bcafde2` on `phase-7-work` branch

---

## 🎯 Goal

User никогда не выбирает модель сам. Система автоматически:
1. **Классифицирует** запрос (chat / reasoning / code) через bge-m3-zeroshot
2. **Применяет tier enforcement** (downgrade если tier не позволяет модель)
3. **Роутит** через LiteLLM pre_call hook с правильным model override

**Результат:** Free/$30/$50/$100 tiers с автоматическим model gating, backward compat с `/think` и `/code` командами.

---

## ✅ Current state (verified post-Phase-7B)

### Alex1 (96 GB VRAM, 77 GB used, 19 GB headroom)
- `kyc-vllm-reasoning` — heavy (sakamakismile Qwen3.6-35B NVFP4, untouched)
- `kyc-vllm-coder-new` :8005 — coder (huihui Qwen3-Coder-30B, BF16→FP8 on-load)
- `kyc-readerlm` :8083 — Phase 7A

### Alex2 (24 GB VRAM, 10 GB used, 14 GB headroom)
- `kyc-llamacpp-light` :8080 — light (huihui Qwen3.5-9B Q5)
- `kyc-llamacpp-embedding` :8084 — embedding (Qwen3-Embedding-0.6B Q8)
- `kyc-crawl4ai` :11235 — Phase 7A

### Infrastructure
- `kyc-litellm-proxy-1` :4000 — gateway
- `kyc-telegram-bot-1` — bot
- Existing LiteLLM aliases: `kus-reasoning`, `kus-coder`, `kus-chat`, `kus-embed` (legacy naming preserved from Session A Commit 12 deviation — router hooks hardcode this)
- Phase 6A eval baseline: **75.76%** (post-Phase-7B)
- `make test-all`: **399 passed, 3 skipped**

### VRAM budget for new router
- Alex2 has 14 GB headroom
- bge-m3-zeroshot-v2.0 needs ~1.5-2 GB VRAM (or CPU-only works too)
- Target: deploy on Alex2 :8085, use 2 GB VRAM comfortably

---

## 🏗️ Architecture — тrёxlevel router

```
┌─ User query arrives (Telegram or zeroClaw API) ─────────────┐
│                                                               │
│ LEVEL 1: Explicit commands (< 1ms)                           │
│   /code ... → category=code (force, skip Level 2)             │
│   /think ... → category=reasoning (force, skip Level 2)       │
│                                                               │
│ LEVEL 2: bge-m3-zeroshot classify (30-50ms)                  │
│   POST http://alex2:8085/route                                │
│   → category: chat | reasoning | code                        │
│   → confidence: 0.0-1.0                                      │
│   If confidence < 0.5 → fall back to tier default            │
│                                                               │
│ LEVEL 3: Tier enforcement (< 1ms)                            │
│   TIER_MATRIX[tier] ∩ category                                │
│   If category allowed → route to matching model              │
│   Else → downgrade via chain: code → reasoning → chat        │
│                                                               │
│ Final: LiteLLM data["model"] overridden, proxies to correct  │
│ backend (kus-reasoning / kus-coder / kus-chat)               │
└──────────────────────────────────────────────────────────────┘
```

---

## 🔢 Tier matrix (hard allowlist)

```python
TIER_MATRIX = {
    "free": {
        "allowed": ["chat"],
        "default": "chat",
        "rpd": 10,      # requests per day (already enforced elsewhere)
        "max_tokens": 512,
    },
    "chat_30": {
        "allowed": ["chat", "reasoning"],
        "default": "chat",
        "rpd": 100,
        "max_tokens": 2048,
    },
    "chat_50": {
        "allowed": ["chat", "reasoning", "code"],
        "default": "chat",
        "rpd": 500,
        "max_tokens": 4096,
    },
    "api_100": {
        "allowed": ["chat", "reasoning", "code", "embedding"],
        "default": "reasoning",
        "rpd": 3000,
        "max_tokens": 8192,
        "can_override": True,  # API users can set X-Auto-Route: false
    },
}

CATEGORY_TO_ALIAS = {
    "chat": "kus-chat",
    "reasoning": "kus-reasoning",
    "code": "kus-coder",
    "embedding": "kus-embed",
}

DOWNGRADE_CHAIN = ["code", "reasoning", "chat"]  # descending priority
```

**Downgrade examples:**
- Free tier asks `/code` → `code` not in allowed → downgrade `code→reasoning` (not allowed) → `reasoning→chat` → **chat** ✓
- $30 tier asks `/code` → `code` not in allowed → downgrade `code→reasoning` (allowed) → **reasoning** ✓
- $50 tier asks `/code` → `code` in allowed → **code** ✓

---

## 📦 8 atomic commits

### SESSION plan

All 8 commits fit in **one session** (~2-3 hours). No mandatory human pause (auto-routing failure mode is graceful degradation to tier default, not disaster).

---

### Commit 1 — `feat(router): deploy bge-m3-zeroshot service on Alex2:8085`

**What:** Standalone FastAPI service wrapping `MoritzLaurer/bge-m3-zeroshot-v2.0`.

**Where:** Alex2 (has 14 GB VRAM headroom, CPU also available fallback).

**Files:**

Create `/data/kyc/deployment/alex2/router-service/Dockerfile`:
```dockerfile
FROM python:3.11-slim

WORKDIR /app

RUN pip install --no-cache-dir \
    fastapi==0.115.0 \
    uvicorn[standard]==0.32.0 \
    transformers==4.45.2 \
    torch==2.5.1 \
    prometheus-client==0.21.0

COPY router_service.py /app/

EXPOSE 8085

HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
    CMD curl -f http://localhost:8085/health || exit 1

CMD ["uvicorn", "router_service:app", "--host", "0.0.0.0", "--port", "8085", "--workers", "2"]
```

Create `/data/kyc/deployment/alex2/router-service/router_service.py`:
```python
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from transformers import pipeline
from prometheus_client import Counter, Histogram, generate_latest, CONTENT_TYPE_LATEST
from fastapi.responses import Response
import torch
import time
import logging

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = FastAPI(title="KycAI Router Service")

# Load classifier once at startup
DEVICE = 0 if torch.cuda.is_available() else -1
classifier = pipeline(
    "zero-shot-classification",
    model="MoritzLaurer/bge-m3-zeroshot-v2.0",
    device=DEVICE,
)

# Labels with bilingual RU+EN descriptions for better multilingual accuracy
CANDIDATE_LABELS = {
    "chat": "casual conversation, greeting, or simple everyday question",
    "reasoning": "deep analysis, reasoning, complex explanation, or multi-step problem solving",
    "code": "programming, code writing, debugging, refactoring, or software development",
}
LABELS_LIST = list(CANDIDATE_LABELS.values())
LABEL_TO_CATEGORY = {v: k for k, v in CANDIDATE_LABELS.items()}

# Prometheus metrics
route_requests_total = Counter(
    "kycai_router_requests_total",
    "Total routing requests",
    ["category", "confidence_bucket"]
)
route_latency = Histogram(
    "kycai_router_latency_seconds",
    "Routing classification latency",
    buckets=[0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0, 2.0]
)
route_errors_total = Counter(
    "kycai_router_errors_total",
    "Router service errors",
    ["error_type"]
)


class RouteRequest(BaseModel):
    query: str
    max_length: int = 2000  # truncate long queries


class RouteResponse(BaseModel):
    category: str
    confidence: float
    all_scores: dict
    latency_ms: float


@app.get("/health")
def health():
    return {"status": "ok", "model": "MoritzLaurer/bge-m3-zeroshot-v2.0", "device": "cuda" if DEVICE == 0 else "cpu"}


@app.get("/metrics")
def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.post("/route", response_model=RouteResponse)
def route(req: RouteRequest):
    start = time.time()
    try:
        query = req.query[:req.max_length] if len(req.query) > req.max_length else req.query
        
        if not query.strip():
            route_errors_total.labels(error_type="empty_query").inc()
            raise HTTPException(status_code=400, detail="Empty query")
        
        result = classifier(query, candidate_labels=LABELS_LIST)
        top_label = result["labels"][0]
        category = LABEL_TO_CATEGORY[top_label]
        confidence = float(result["scores"][0])
        
        all_scores = {
            LABEL_TO_CATEGORY[label]: float(score)
            for label, score in zip(result["labels"], result["scores"])
        }
        
        latency = time.time() - start
        route_latency.observe(latency)
        
        conf_bucket = "high" if confidence >= 0.7 else ("medium" if confidence >= 0.5 else "low")
        route_requests_total.labels(category=category, confidence_bucket=conf_bucket).inc()
        
        return RouteResponse(
            category=category,
            confidence=confidence,
            all_scores=all_scores,
            latency_ms=latency * 1000,
        )
    except HTTPException:
        raise
    except Exception as e:
        route_errors_total.labels(error_type="classification_error").inc()
        logger.exception("Route classification failed")
        raise HTTPException(status_code=500, detail=str(e))
```

Add to `/data/kyc/deployment/alex2/docker-compose.alex2.yml`:
```yaml
  router-service:
    build:
      context: ./router-service
      dockerfile: Dockerfile
    container_name: kyc-router-service
    restart: unless-stopped
    ports:
      - "8085:8085"
    networks:
      - kus-internal
    environment:
      - HF_HOME=/models/hf-cache
      - TRANSFORMERS_CACHE=/models/hf-cache
    volumes:
      - /data/kyc/hf-cache:/models/hf-cache
    healthcheck:
      test: ["CMD", "curl", "-f", "http://localhost:8085/health"]
      interval: 30s
      timeout: 10s
      retries: 5
      start_period: 120s  # model load takes ~60s on first run
```

**Deploy:**
```bash
ssh alex2
cd /data/kyc/deployment/alex2
docker compose -f docker-compose.alex2.yml up -d --build router-service

# Wait for model load
sleep 90

# Smoke test
curl http://localhost:8085/health
curl -X POST http://localhost:8085/route \
  -H "Content-Type: application/json" \
  -d '{"query": "напиши функцию сортировки на Python"}'
# Expected: {"category": "code", "confidence": 0.8+, ...}

curl -X POST http://localhost:8085/route \
  -d '{"query": "привет как дела"}'
# Expected: {"category": "chat", ...}

curl -X POST http://localhost:8085/route \
  -d '{"query": "проанализируй философию Канта"}'
# Expected: {"category": "reasoning", ...}

curl http://localhost:8085/metrics | head -20
```

**Acceptance:**
- Health check returns 200
- 3 test queries correctly classified
- Metrics endpoint responds
- VRAM usage on Alex2 ~2 GB added
- `make test-all`: 399 passed 3 skipped

---

### Commit 2 — `feat(router): AutoRouterHook LiteLLM pre_call_hook module`

**What:** Python module for LiteLLM `async_pre_call_hook` that intercepts all chat completions.

**Where:** `/opt/kyc/src/kycai/routing/auto_router_hook.py` (new file)

**Files:**

Create `/opt/kyc/src/kycai/routing/__init__.py`:
```python
"""Auto-routing module for Phase 7C."""
from .auto_router_hook import AutoRouterHook, TIER_MATRIX, CATEGORY_TO_ALIAS

__all__ = ["AutoRouterHook", "TIER_MATRIX", "CATEGORY_TO_ALIAS"]
```

Create `/opt/kyc/src/kycai/routing/auto_router_hook.py`:
```python
"""
LiteLLM pre_call_hook that auto-routes requests based on content + tier.

Level 1: explicit /code /think commands (forced)
Level 2: bge-m3-zeroshot classification
Level 3: tier enforcement with downgrade chain
"""
from __future__ import annotations

import logging
import os
from typing import Any, Literal, Optional

import httpx
from litellm.integrations.custom_logger import CustomLogger
from prometheus_client import Counter, Histogram

logger = logging.getLogger(__name__)

# Tier access matrix
TIER_MATRIX: dict[str, dict[str, Any]] = {
    "free": {
        "allowed": ["chat"],
        "default": "chat",
        "rpd": 10,
        "max_tokens": 512,
    },
    "chat_30": {
        "allowed": ["chat", "reasoning"],
        "default": "chat",
        "rpd": 100,
        "max_tokens": 2048,
    },
    "chat_50": {
        "allowed": ["chat", "reasoning", "code"],
        "default": "chat",
        "rpd": 500,
        "max_tokens": 4096,
    },
    "api_100": {
        "allowed": ["chat", "reasoning", "code", "embedding"],
        "default": "reasoning",
        "rpd": 3000,
        "max_tokens": 8192,
        "can_override": True,
    },
}

# Preserve legacy kus-* naming from Session A Commit 12 deviation
CATEGORY_TO_ALIAS: dict[str, str] = {
    "chat": "kus-chat",
    "reasoning": "kus-reasoning",
    "code": "kus-coder",
    "embedding": "kus-embed",
}

# Downgrade chain: code is most demanding, chat is least
DOWNGRADE_CHAIN: list[str] = ["code", "reasoning", "chat"]

# Prometheus metrics
routing_decisions_total = Counter(
    "kycai_routing_decisions_total",
    "Total auto-routing decisions",
    ["tier", "classified", "final", "downgraded"],
)
routing_latency = Histogram(
    "kycai_routing_latency_seconds",
    "Auto-routing decision latency (incl. bge-m3 call)",
    buckets=[0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0, 2.0],
)
router_service_failures = Counter(
    "kycai_router_service_failures_total",
    "Failures calling bge-m3 router service",
    ["error_type"],
)


def enforce_tier(classified: str, tier: str) -> tuple[str, bool]:
    """
    Apply tier enforcement with downgrade chain.
    
    Returns: (final_category, was_downgraded)
    """
    tier_config = TIER_MATRIX.get(tier, TIER_MATRIX["free"])
    allowed = tier_config["allowed"]
    
    if classified in allowed:
        return classified, False
    
    # Downgrade — find highest-tier allowed category in chain
    try:
        start_idx = DOWNGRADE_CHAIN.index(classified)
    except ValueError:
        start_idx = 0
    
    for candidate in DOWNGRADE_CHAIN[start_idx:]:
        if candidate in allowed:
            return candidate, True
    
    # Fallback: tier default
    return tier_config["default"], True


class AutoRouterHook(CustomLogger):
    """Auto-routes model based on query content + user tier."""

    def __init__(self) -> None:
        super().__init__()
        self.router_url = os.environ.get("ROUTER_URL", "http://10.200.0.2:8085")
        self.confidence_threshold = float(os.environ.get("ROUTER_CONFIDENCE_THRESHOLD", "0.5"))
        self.timeout = float(os.environ.get("ROUTER_TIMEOUT_SECONDS", "2.0"))
        self._client: Optional[httpx.AsyncClient] = None
        logger.info(
            "AutoRouterHook initialized: router=%s threshold=%.2f",
            self.router_url, self.confidence_threshold,
        )

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self.timeout)
        return self._client

    async def _classify(self, query: str) -> tuple[Optional[str], float]:
        """Call bge-m3 router service. Returns (category, confidence) or (None, 0) on failure."""
        try:
            client = await self._get_client()
            response = await client.post(
                f"{self.router_url}/route",
                json={"query": query[:2000]},
            )
            response.raise_for_status()
            data = response.json()
            return data["category"], float(data["confidence"])
        except httpx.TimeoutException:
            router_service_failures.labels(error_type="timeout").inc()
            logger.warning("Router service timeout")
            return None, 0.0
        except httpx.HTTPError as e:
            router_service_failures.labels(error_type="http_error").inc()
            logger.warning("Router service HTTP error: %s", e)
            return None, 0.0
        except Exception as e:
            router_service_failures.labels(error_type="unknown").inc()
            logger.exception("Router service unexpected error")
            return None, 0.0

    async def async_pre_call_hook(
        self,
        user_api_key_dict,  # UserAPIKeyAuth
        cache,  # DualCache
        data: dict,
        call_type: Literal[
            "completion", "text_completion", "embeddings",
            "image_generation", "moderation", "audio_transcription",
        ],
    ) -> Optional[dict]:
        """Intercept request, auto-route model based on content + tier."""
        import time
        start = time.time()

        # Only process chat completions (skip embeddings, moderation etc.)
        if call_type != "completion":
            return data

        # Get tier from virtual key metadata
        tier = "free"  # safe default
        if user_api_key_dict and hasattr(user_api_key_dict, "metadata"):
            tier = user_api_key_dict.metadata.get("tier", "free") if user_api_key_dict.metadata else "free"

        # Check for explicit opt-out (API users with can_override)
        tier_config = TIER_MATRIX.get(tier, TIER_MATRIX["free"])
        if tier_config.get("can_override") and data.get("metadata", {}).get("x-auto-route") == "false":
            explicit_model = data.get("model", "")
            # Verify explicit choice is in allowed list
            for category, alias in CATEGORY_TO_ALIAS.items():
                if explicit_model == alias and category in tier_config["allowed"]:
                    logger.info("Auto-route bypassed for api_100 user: model=%s", explicit_model)
                    return data
            # Fall through to auto-routing if explicit choice invalid

        # Extract last user message
        messages = data.get("messages", [])
        last_user_msg = ""
        for msg in reversed(messages):
            if isinstance(msg, dict) and msg.get("role") == "user":
                content = msg.get("content", "")
                if isinstance(content, str):
                    last_user_msg = content
                elif isinstance(content, list):
                    # Handle multimodal — take first text part
                    for part in content:
                        if isinstance(part, dict) and part.get("type") == "text":
                            last_user_msg = part.get("text", "")
                            break
                break

        if not last_user_msg:
            return data

        # LEVEL 1: Explicit commands
        query_stripped = last_user_msg.strip()
        classified_category: Optional[str] = None
        confidence = 1.0
        explicit_command = False

        if query_stripped.startswith("/code"):
            classified_category = "code"
            explicit_command = True
        elif query_stripped.startswith("/think"):
            classified_category = "reasoning"
            explicit_command = True

        # LEVEL 2: Zero-shot classification
        if classified_category is None:
            category, conf = await self._classify(last_user_msg)
            if category is not None and conf >= self.confidence_threshold:
                classified_category = category
                confidence = conf
            else:
                # Router failed or low confidence → use tier default
                classified_category = tier_config["default"]
                confidence = conf

        # LEVEL 3: Tier enforcement
        final_category, was_downgraded = enforce_tier(classified_category, tier)
        final_alias = CATEGORY_TO_ALIAS.get(final_category, CATEGORY_TO_ALIAS["chat"])

        # Record decision
        latency = time.time() - start
        routing_latency.observe(latency)
        routing_decisions_total.labels(
            tier=tier,
            classified=classified_category,
            final=final_category,
            downgraded=str(was_downgraded).lower(),
        ).inc()

        # Override model in request
        original_model = data.get("model", "unknown")
        data["model"] = final_alias

        # Auto-enable thinking mode for reasoning on heavy
        if final_category == "reasoning" and not explicit_command:
            data.setdefault("extra_body", {})
            if "chat_template_kwargs" not in data["extra_body"]:
                data["extra_body"]["chat_template_kwargs"] = {}
            data["extra_body"]["chat_template_kwargs"].setdefault("enable_thinking", True)

        # Store routing decision in metadata for logging
        data.setdefault("metadata", {})
        data["metadata"]["auto_routing"] = {
            "original_model": original_model,
            "classified": classified_category,
            "final_category": final_category,
            "final_alias": final_alias,
            "confidence": round(confidence, 3),
            "tier": tier,
            "downgraded": was_downgraded,
            "explicit_command": explicit_command,
            "latency_ms": round(latency * 1000, 2),
        }

        logger.debug(
            "Routed: tier=%s original=%s classified=%s final=%s downgraded=%s conf=%.2f",
            tier, original_model, classified_category, final_alias, was_downgraded, confidence,
        )

        return data


# Module-level instance for LiteLLM config
proxy_handler_instance = AutoRouterHook()
```

**Acceptance:**
- File compiles without errors
- Module imports cleanly from Python
- `make test-all` still green (hook not yet active, just registered)

---

### Commit 3 — `test(router): unit tests for AutoRouterHook`

**What:** Unit tests for tier enforcement + edge cases (router service mocked).

**Where:** `/opt/kyc/tests/unit/test_auto_router_hook.py` (new)

**Files:**

Create `/opt/kyc/tests/unit/test_auto_router_hook.py`:
```python
"""Unit tests for AutoRouterHook — Phase 7C."""
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kycai.routing.auto_router_hook import (
    AutoRouterHook,
    TIER_MATRIX,
    CATEGORY_TO_ALIAS,
    enforce_tier,
)


# === Tier enforcement tests ===

def test_enforce_tier_free_chat_allowed():
    final, downgraded = enforce_tier("chat", "free")
    assert final == "chat"
    assert not downgraded


def test_enforce_tier_free_code_downgrades_to_chat():
    final, downgraded = enforce_tier("code", "free")
    assert final == "chat"
    assert downgraded


def test_enforce_tier_free_reasoning_downgrades_to_chat():
    final, downgraded = enforce_tier("reasoning", "free")
    assert final == "chat"
    assert downgraded


def test_enforce_tier_chat_30_code_downgrades_to_reasoning():
    final, downgraded = enforce_tier("code", "chat_30")
    assert final == "reasoning"
    assert downgraded


def test_enforce_tier_chat_30_reasoning_allowed():
    final, downgraded = enforce_tier("reasoning", "chat_30")
    assert final == "reasoning"
    assert not downgraded


def test_enforce_tier_chat_50_code_allowed():
    final, downgraded = enforce_tier("code", "chat_50")
    assert final == "code"
    assert not downgraded


def test_enforce_tier_api_100_all_categories_allowed():
    for category in ["chat", "reasoning", "code", "embedding"]:
        final, downgraded = enforce_tier(category, "api_100")
        assert final == category
        assert not downgraded


def test_enforce_tier_unknown_tier_defaults_to_free():
    final, downgraded = enforce_tier("code", "enterprise_xxx")
    # Unknown tier → uses free config → downgrade
    assert final == "chat"
    assert downgraded


# === Hook behavior tests (with mocked router service) ===

@pytest.fixture
def hook():
    return AutoRouterHook()


@pytest.fixture
def mock_user_key_free():
    mock = MagicMock()
    mock.metadata = {"tier": "free"}
    return mock


@pytest.fixture
def mock_user_key_50():
    mock = MagicMock()
    mock.metadata = {"tier": "chat_50"}
    return mock


@pytest.fixture
def mock_user_key_100():
    mock = MagicMock()
    mock.metadata = {"tier": "api_100"}
    return mock


@pytest.mark.asyncio
async def test_pre_call_hook_explicit_think_command(hook, mock_user_key_50):
    data = {
        "model": "kus-auto",
        "messages": [{"role": "user", "content": "/think почему небо синее"}],
    }
    result = await hook.async_pre_call_hook(mock_user_key_50, None, data, "completion")
    assert result["model"] == "kus-reasoning"
    assert result["metadata"]["auto_routing"]["explicit_command"] is True
    assert result["metadata"]["auto_routing"]["classified"] == "reasoning"


@pytest.mark.asyncio
async def test_pre_call_hook_explicit_code_command_free_downgrades(hook, mock_user_key_free):
    data = {
        "model": "kus-auto",
        "messages": [{"role": "user", "content": "/code write python function"}],
    }
    result = await hook.async_pre_call_hook(mock_user_key_free, None, data, "completion")
    # Free tier: code → downgrades → chat
    assert result["model"] == "kus-chat"
    assert result["metadata"]["auto_routing"]["downgraded"] is True


@pytest.mark.asyncio
async def test_pre_call_hook_router_failure_falls_back_to_default(hook, mock_user_key_50):
    data = {
        "model": "kus-auto",
        "messages": [{"role": "user", "content": "some ambiguous query"}],
    }
    with patch.object(hook, "_classify", AsyncMock(return_value=(None, 0.0))):
        result = await hook.async_pre_call_hook(mock_user_key_50, None, data, "completion")
    # Router failed → tier chat_50 default = chat
    assert result["model"] == "kus-chat"


@pytest.mark.asyncio
async def test_pre_call_hook_low_confidence_falls_back_to_default(hook, mock_user_key_50):
    data = {
        "model": "kus-auto",
        "messages": [{"role": "user", "content": "ambiguous query"}],
    }
    with patch.object(hook, "_classify", AsyncMock(return_value=("code", 0.3))):  # low conf
        result = await hook.async_pre_call_hook(mock_user_key_50, None, data, "completion")
    # Low confidence → tier default
    assert result["model"] == "kus-chat"


@pytest.mark.asyncio
async def test_pre_call_hook_high_confidence_code_chat_50(hook, mock_user_key_50):
    data = {
        "model": "kus-auto",
        "messages": [{"role": "user", "content": "write a python function"}],
    }
    with patch.object(hook, "_classify", AsyncMock(return_value=("code", 0.9))):
        result = await hook.async_pre_call_hook(mock_user_key_50, None, data, "completion")
    assert result["model"] == "kus-coder"
    assert result["metadata"]["auto_routing"]["downgraded"] is False


@pytest.mark.asyncio
async def test_pre_call_hook_api_100_explicit_override_respected(hook, mock_user_key_100):
    data = {
        "model": "kus-coder",
        "messages": [{"role": "user", "content": "hi"}],  # chat-ish but user forced coder
        "metadata": {"x-auto-route": "false"},
    }
    result = await hook.async_pre_call_hook(mock_user_key_100, None, data, "completion")
    # API user with x-auto-route: false → explicit kus-coder respected
    assert result["model"] == "kus-coder"


@pytest.mark.asyncio
async def test_pre_call_hook_non_completion_calls_pass_through(hook, mock_user_key_50):
    data = {"model": "kus-embed", "input": "test"}
    result = await hook.async_pre_call_hook(mock_user_key_50, None, data, "embeddings")
    # Embeddings pass through unchanged
    assert result["model"] == "kus-embed"


@pytest.mark.asyncio
async def test_pre_call_hook_empty_messages_passes_through(hook, mock_user_key_50):
    data = {"model": "kus-chat", "messages": []}
    result = await hook.async_pre_call_hook(mock_user_key_50, None, data, "completion")
    assert result["model"] == "kus-chat"


@pytest.mark.asyncio
async def test_pre_call_hook_no_tier_defaults_to_free(hook):
    mock_key = MagicMock()
    mock_key.metadata = {}  # no tier
    data = {
        "model": "kus-auto",
        "messages": [{"role": "user", "content": "/code write function"}],
    }
    result = await hook.async_pre_call_hook(mock_key, None, data, "completion")
    # No tier → free → code downgrades → chat
    assert result["model"] == "kus-chat"


@pytest.mark.asyncio
async def test_pre_call_hook_thinking_auto_enabled_for_reasoning(hook, mock_user_key_50):
    data = {
        "model": "kus-auto",
        "messages": [{"role": "user", "content": "explain quantum mechanics"}],
    }
    with patch.object(hook, "_classify", AsyncMock(return_value=("reasoning", 0.85))):
        result = await hook.async_pre_call_hook(mock_user_key_50, None, data, "completion")
    # reasoning auto-classified → enable_thinking should be set
    assert result["extra_body"]["chat_template_kwargs"]["enable_thinking"] is True
```

**Run tests:**
```bash
cd /opt/kyc
pip install pytest-asyncio  # if not already installed
make test-all
```

**Acceptance:**
- ~15 new tests pass (bringing total to 414+ passed, 3 skipped)
- Tests isolated from live router service via mocks

---

### Commit 4 — `feat(litellm): register AutoRouterHook in LiteLLM config`

**What:** Hook up `AutoRouterHook` as LiteLLM callback so it fires on every completion request.

**Where:** `/opt/kyc/config/litellm-config.yaml` (or wherever LiteLLM config lives — Claude Code must find via `find /opt/kyc -name 'litellm*.yaml' 2>/dev/null`)

**Files:**

1. Verify path:
```bash
find /opt/kyc -name "litellm*.yaml" -not -path "*/node_modules/*" 2>/dev/null
```

2. Update config. Add at top level:
```yaml
litellm_settings:
  callbacks: ["kycai.routing.auto_router_hook.proxy_handler_instance"]
  # ... existing settings unchanged
```

3. Add environment variables to `.env`:
```bash
ROUTER_URL=http://10.200.0.2:8085
ROUTER_CONFIDENCE_THRESHOLD=0.5
ROUTER_TIMEOUT_SECONDS=2.0
```

4. Add same to `.env.example` (with placeholder/default values).

5. Ensure `kycai` package is on Python path for LiteLLM container. Check `docker-compose.yml` for `litellm-proxy` service — volumes should include `/opt/kyc/src:/app/src:ro` or similar. If not, add it.

6. Apply config:
```bash
docker compose up -d --force-recreate litellm-proxy
# Per CLAUDE.md bind-mount inode trap — full recreate, not /config/reload
sleep 10

# Verify callback registered
docker logs --tail 50 kyc-litellm-proxy-1 | grep -i "callback\|auto_router\|router"

# Smoke test
curl -X POST http://localhost:4000/v1/chat/completions \
  -H "Authorization: Bearer $LITELLM_MASTER_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "kus-chat",
    "messages": [{"role": "user", "content": "напиши функцию"}]
  }'
# Check response + LiteLLM logs — should show auto_routing metadata in logs
docker logs --tail 30 kyc-litellm-proxy-1 | grep -i "auto_routing\|routed"
```

**Acceptance:**
- LiteLLM starts without errors (callback loads)
- Smoke test completion returns response
- Logs show `AutoRouterHook initialized` and routing decisions
- `make test-all`: 414+ passed, 3 skipped

---

### Commit 5 — `feat(litellm): virtual key tier metadata support`

**What:** Ensure LiteLLM virtual keys store `tier` in metadata so hook can read it.

**Where:** Database migration or existing key management.

**Files:**

1. Check if existing virtual keys have tier:
```bash
docker compose exec litellm-proxy curl -s \
  -H "Authorization: Bearer $LITELLM_MASTER_KEY" \
  http://localhost:4000/key/info?key=sk-... \
  | python3 -m json.tool
```

2. Create migration script `/opt/kyc/scripts/migrate_tier_metadata.py`:
```python
"""
Backfill tier metadata for existing LiteLLM virtual keys.

Usage:
  python scripts/migrate_tier_metadata.py --dry-run
  python scripts/migrate_tier_metadata.py --apply
"""
import argparse
import os
import sys

import httpx


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", default=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    apply = args.apply

    master_key = os.environ.get("LITELLM_MASTER_KEY")
    if not master_key:
        sys.exit("LITELLM_MASTER_KEY not set")

    base_url = os.environ.get("LITELLM_URL", "http://localhost:4000")

    client = httpx.Client(timeout=30.0)
    
    # List all keys
    resp = client.get(
        f"{base_url}/key/list",
        headers={"Authorization": f"Bearer {master_key}"},
    )
    resp.raise_for_status()
    keys = resp.json().get("keys", [])

    print(f"Found {len(keys)} virtual keys")
    for key_info in keys:
        token = key_info.get("token")
        metadata = key_info.get("metadata") or {}
        current_tier = metadata.get("tier")
        if current_tier:
            print(f"  {token[:16]}...: tier={current_tier} (already set)")
            continue

        # Determine tier from budget or default to free
        budget = key_info.get("max_budget", 0) or 0
        if budget >= 100:
            new_tier = "api_100"
        elif budget >= 50:
            new_tier = "chat_50"
        elif budget >= 30:
            new_tier = "chat_30"
        else:
            new_tier = "free"

        print(f"  {token[:16]}...: budget=${budget} → tier={new_tier}")
        if apply:
            update_resp = client.post(
                f"{base_url}/key/update",
                headers={"Authorization": f"Bearer {master_key}"},
                json={"key": token, "metadata": {**metadata, "tier": new_tier}},
            )
            update_resp.raise_for_status()
            print(f"    applied")


if __name__ == "__main__":
    main()
```

3. Run dry-run first, then apply:
```bash
cd /opt/kyc
python scripts/migrate_tier_metadata.py --dry-run
# Review output, if OK:
python scripts/migrate_tier_metadata.py --apply
```

4. Document in README how to create new keys with tier:
```bash
# Create $50 tier key
curl -X POST http://localhost:4000/key/generate \
  -H "Authorization: Bearer $LITELLM_MASTER_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "metadata": {"tier": "chat_50"},
    "max_budget": 50.00,
    "duration": "30d"
  }'
```

**Acceptance:**
- Script runs without errors
- Existing keys backfilled with tier
- New keys can be created with tier metadata
- `make test-all` still green

---

### Commit 6 — `feat(telegram): deprecate /think /code UI but keep as hints`

**What:** Telegram bot no longer shows "pick model" buttons. `/think` and `/code` remain as explicit hints for power users, but auto-routing handles everything else.

**Where:** `/opt/kyc/src/kycai/telegram/` (exact files TBD — Claude Code finds them)

**Files:**

1. Find existing model selection UI:
```bash
grep -rn "InlineKeyboardButton\|ReplyKeyboardButton\|select_model\|model_choice" /opt/kyc/src/kycai/telegram/
```

2. Remove model selection keyboards from bot handlers. Replace with single "auto" flow.

3. Update `/profile` or `/status` command to show:
   - Current tier
   - Allowed models (from TIER_MATRIX)
   - Daily usage
   - Auto-routing active ✓

4. Keep `/think` and `/code` as valid commands — AutoRouterHook already handles them at Level 1.

5. Update user-facing help/welcome message:
   - Remove "choose a model" instructions
   - Add note: "Система автоматически выбирает лучшую модель для вашего запроса"
   - Mention `/think` and `/code` as optional override hints

6. Run test suite + live smoke test:
```bash
make test-all

# Telegram smoke test (manual, during commit)
# Send "привет" → should route to kus-chat
# Send "напиши код reverse строки" → should route to kus-coder (if $50 tier) or kus-reasoning (if $30)
# Send "/think объясни квантовую запутанность" → force reasoning
```

**Acceptance:**
- Model selection UI removed from Telegram
- `/think` and `/code` commands still work (Level 1 routing)
- `/profile` shows new auto-routing info
- `make test-all`: 414+ passed

---

### Commit 7 — `feat(observability): Grafana dashboard for routing metrics`

**What:** Grafana panels showing routing distribution, confidence, latency, downgrade rate.

**Where:** Existing Grafana config (find via `find /opt/kyc -name 'dashboards*' -o -name '*grafana*'`)

**Files:**

1. Find Grafana config:
```bash
find /opt/kyc -type d -name "grafana*" -o -name "dashboards" 2>/dev/null | head
```

2. Add dashboard JSON (Claude Code generates based on existing dashboard structure):

```json
{
  "dashboard": {
    "title": "KycAI — Auto-Routing (Phase 7C)",
    "panels": [
      {
        "title": "Routing Decisions by Tier & Category",
        "type": "bargauge",
        "targets": [{
          "expr": "sum by (tier, final) (rate(kycai_routing_decisions_total[5m]))"
        }]
      },
      {
        "title": "Confidence Distribution",
        "type": "histogram",
        "targets": [{
          "expr": "kycai_router_latency_seconds_bucket"
        }]
      },
      {
        "title": "Downgrade Rate per Tier",
        "type": "graph",
        "targets": [{
          "expr": "sum by (tier) (rate(kycai_routing_decisions_total{downgraded=\"true\"}[5m])) / sum by (tier) (rate(kycai_routing_decisions_total[5m]))"
        }]
      },
      {
        "title": "Router P95 Latency",
        "type": "graph",
        "targets": [{
          "expr": "histogram_quantile(0.95, rate(kycai_routing_latency_seconds_bucket[5m]))"
        }]
      },
      {
        "title": "Router Service Failures",
        "type": "graph",
        "targets": [{
          "expr": "sum by (error_type) (rate(kycai_router_service_failures_total[5m]))"
        }]
      }
    ]
  }
}
```

3. Import/deploy dashboard.

4. If Grafana integration is complex (> 30 min work), simplify to **documentation-only**:
   - Write `docs/observability/routing-metrics.md` describing metric names and Grafana queries
   - Leave actual panel creation as manual task for user

**Acceptance:**
- Metrics collected and visible (even if via `curl /metrics`)
- Documentation for dashboard either auto-imported OR clearly documented
- `make test-all` still green

---

### Commit 8 — `docs(router): Phase 7C completion report + operational docs`

**What:** Final documentation and closure.

**Files:**

1. Write `/opt/kyc/logs/phase-7C-complete.md`:
   - All 8 commits with SHAs
   - Architecture diagram
   - Routing decision examples
   - Performance numbers (P95 latency, classification accuracy on test set)
   - Known issues / caveats
   - Future work (Phase 7D+)

2. Update `/opt/kyc/docs/README.md`:
   - New section: "Auto-routing architecture"
   - Tier matrix table
   - How to create virtual keys with tiers
   - How `/think` and `/code` work as hints
   - Troubleshooting: "My request went to wrong model"

3. Write `/opt/kyc/docs/ops/routing-troubleshooting.md`:
   - How to check routing decision for a request (from LiteLLM logs)
   - How to override routing (X-Auto-Route: false for api_100)
   - How to adjust tier matrix (TIER_MATRIX dict)
   - How to add new route categories (utterances + CATEGORY_TO_ALIAS)
   - How to retrain/update bge-m3 classifier (it's zero-shot, just change labels)

4. Run final acceptance test:
```bash
cd /opt/kyc
make test-all  # 414+ passed, 3 skipped
```

5. Final commit closes Phase 7 entirely.

**Acceptance:**
- Complete report written
- Operational docs updated
- Final test-all green

---

## 🛡️ Absolute rules (protocol inherited from Phase 7A/7B)

- ❌ **Never force-push**
- ❌ **Never push to `master` branch during Phase 7**
- ❌ **Never touch `kyc-api-blue-1` / `kyc-api-green-1`** (user's Ubuntu auto-update system)
- ❌ **Never touch Phase 7A services** (`kyc-readerlm`, `kyc-crawl4ai`)
- ❌ **Never touch Phase 7B model containers** (`kyc-vllm-reasoning`, `kyc-vllm-coder-new`, `kyc-llamacpp-light`, `kyc-llamacpp-embedding`)
- ❌ **Never modify LiteLLM aliases `kus-reasoning`, `kus-coder`, `kus-chat`, `kus-embed`** (added in Session A Commit 12)
- ❌ **Never skip `make test-all`** between commits
- ❌ **Never commit secrets** to `.env.example` (HF_TOKEN lesson learned)

## ⚠️ Automatic rollback triggers

- `make test-all` RED after 3 fix attempts → `git reset --hard HEAD~1`, STOP
- `kyc-router-service` unhealthy for >5 min → `docker compose down router-service`, document issue, STOP
- LiteLLM 500 errors after hook registration → revert config, recreate litellm-proxy, STOP
- Telegram bot 503s post-Commit 6 → revert commit, restart bot, STOP

## 🚨 Escalation conditions (STOP even with green tests)

- Phase boundary (Phase 7C complete) — always write report + STOP
- Unexpected multi-file diff (>30 files in one commit) → STOP, ask human
- bge-m3-zeroshot classification accuracy < 80% on test set → document, continue but flag
- Any live user-facing 4xx/5xx spike during rollout → STOP

## 🎯 Success criteria for Phase 7C complete

All must be true:

- [ ] 8 commits landed on phase-7-work, all tests green throughout
- [ ] `kyc-router-service` healthy on Alex2:8085
- [ ] AutoRouterHook active in LiteLLM (visible in logs, metrics emitting)
- [ ] Tier matrix enforced (free→chat only, $50→coder, etc. verified)
- [ ] Telegram bot no longer shows model selection UI
- [ ] `/think` and `/code` commands still work as explicit hints
- [ ] Grafana dashboard OR documented metrics in place
- [ ] `logs/phase-7C-complete.md` written
- [ ] Phase 6A eval unchanged or improved (75.76%+)

## 📋 User tasks after Phase 7C complete

- Rotate HF_TOKEN (pending from Phase 7B — runbook at `logs/POST-PHASE-7B-HF-TOKEN-ROTATION.md`)
- Review `logs/phase-7C-complete.md`
- Merge `phase-7-work` → `master` via PR / operator review
- Plan Phase 8 (B2C launch prep): marketing, landing page, payment integration

---

## 🚀 Pre-flight checklist (ОБЯЗАТЕЛЬНО перед Commit 1)

Claude Code MUST verify **before** any changes:

1. `git status` clean on `phase-7-work` branch
2. `git log --oneline -5` HEAD is `bcafde2` (post housekeeping)
3. `make test-all` → **399 passed, 3 skipped**
4. All Phase 7B services healthy:
   - Alex1: `kyc-vllm-reasoning`, `kyc-vllm-coder-new` :8005, `kyc-readerlm` :8083
   - Alex2: `kyc-llamacpp-light` :8080, `kyc-llamacpp-embedding` :8084, `kyc-crawl4ai` :11235
5. LiteLLM proxy healthy with all 4 aliases (`kus-reasoning`, `kus-coder`, `kus-chat`, `kus-embed`) functional
6. Telegram bot responds to ping test
7. No untracked files that would accidentally be committed
8. `recovery-point-before-phase-7` anchor exists and untouched
9. Initialize `logs/phase-7C-progress.log` with timestamp

If ANY check fails → STOP, write report, do not proceed.

---

**Begin pre-flight now. Execute 8 commits sequentially. One concern per commit. Conventional commit messages.**
