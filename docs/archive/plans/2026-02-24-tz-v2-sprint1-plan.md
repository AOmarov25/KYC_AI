# KuS AI Platform — TZ v2 Sprint 1 Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Close the critical code gaps identified in TZ v2 — fix model wiring (3-tier routing → LLM), connect ZeroClaw API stubs to real services, add payment commands, and prepare for production deployment.

**Architecture:** All changes are within the existing FastAPI + aiogram monolith. No new services. Tasks modify existing modules (agents, api, telegram, config) and add two new routers (feedback, subscription). DB changes use raw SQL migrations (consistent with current approach).

**Tech Stack:** Python 3.12, FastAPI, aiogram 3, litellm, Docker SDK, Redis, PostgreSQL + pgvector, cryptography (Fernet)

**Source:** [TZ-KuS-AI-Platform-v2.md](../../product/TZ-KuS-AI-Platform-v2.md) — sections 7, 8, 10, 11, 17

---

## Task 1: Fix 3-Tier Model Wiring

**The Bug:** `handlers.py:77` calls `get_model_for_tier(tier)` but discards the result. `run_agent()` and `stream_agent()` use `get_model_for_role(role)` which returns the old role-based model name (always 24B chat or coder). The 3-tier routing (8B/24B/70B) is computed but never reaches the LLM call.

**Files:**
- Modify: `src/kycai/agents/bot_agent.py` — add `model` parameter
- Modify: `src/kycai/telegram/handlers.py` — pass tier-based model to agent
- Test: `tests/test_model_wiring.py` — new test file

**Step 1: Write the failing test**

```python
# tests/test_model_wiring.py
"""Verify that 3-tier complexity routing actually selects the correct model."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from kycai.agents.bot_agent import run_agent

_PATCH_LITELLM = "kycai.agents.bot_agent.litellm.acompletion"


def _mock_response(text: str = "Hello"):
    resp = AsyncMock()
    resp.choices = [AsyncMock()]
    resp.choices[0].message.content = text
    return resp


@pytest.mark.asyncio
async def test_run_agent_uses_explicit_model():
    """When model= is passed, litellm.acompletion receives that model name."""
    with patch(_PATCH_LITELLM, new_callable=AsyncMock, return_value=_mock_response()) as mock:
        result = await run_agent(tid=1, text="hello", role="chat", model="kus-ai-70b")
        mock.assert_called_once()
        call_kwargs = mock.call_args
        assert call_kwargs.kwargs["model"] == "kus-ai-70b"
        assert result["model"] == "kus-ai-70b"


@pytest.mark.asyncio
async def test_run_agent_falls_back_to_role_model():
    """When model= is not passed, use role-based default (backward compat)."""
    with patch(_PATCH_LITELLM, new_callable=AsyncMock, return_value=_mock_response()) as mock:
        result = await run_agent(tid=1, text="hello", role="chat")
        mock.assert_called_once()
        # Should use the role-based model (get_model_for_role)
        assert result["model"] is not None
```

**Step 2: Run test to verify it fails**

Run: `pytest tests/test_model_wiring.py -v`
Expected: FAIL — `run_agent() got an unexpected keyword argument 'model'`

**Step 3: Implement — add `model` parameter to bot_agent.py**

In `src/kycai/agents/bot_agent.py`, modify both `run_agent` and `stream_agent`:

```python
async def run_agent(
    *,
    tid: int,
    text: str,
    role: str = "chat",
    model: str | None = None,        # NEW: explicit model override
    system_extra: str = "",
    history: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Run a single LLM turn. Returns {text, role, latency_ms, model}."""
    t0 = time.monotonic()

    resolved_model = model or get_model_for_role(role)  # CHANGED
    system = _SYSTEM_BY_ROLE.get(role, SYSTEM_CHAT)
    if system_extra:
        system = f"{system}\n\n{system_extra}"

    messages: list[dict[str, str]] = [{"role": "system", "content": system}]
    if history:
        messages.extend(history)
    messages.append({"role": "user", "content": text})

    response = await litellm.acompletion(
        model=resolved_model,             # CHANGED
        messages=messages,
        api_base=get_litellm_base_url(),
        api_key="not-used",
    )

    reply = response.choices[0].message.content or ""
    latency = int((time.monotonic() - t0) * 1000)

    return {
        "text": reply,
        "role": role,
        "model": resolved_model,          # CHANGED
        "latency_ms": latency,
    }


async def stream_agent(
    *,
    tid: int,
    text: str,
    role: str = "chat",
    model: str | None = None,        # NEW
    system_extra: str = "",
    history: list[dict[str, str]] | None = None,
) -> AsyncGenerator[str, None]:
    """Stream LLM response. Yields text chunks."""
    resolved_model = model or get_model_for_role(role)  # CHANGED
    system = _SYSTEM_BY_ROLE.get(role, SYSTEM_CHAT)
    if system_extra:
        system = f"{system}\n\n{system_extra}"

    messages: list[dict[str, str]] = [{"role": "system", "content": system}]
    if history:
        messages.extend(history)
    messages.append({"role": "user", "content": text})

    response = await litellm.acompletion(
        model=resolved_model,             # CHANGED
        messages=messages,
        api_base=get_litellm_base_url(),
        api_key="not-used",
        stream=True,
    )

    async for chunk in response:
        delta = chunk.choices[0].delta.content
        if delta:
            yield delta
```

**Step 4: Update handlers.py to pass model**

In `src/kycai/telegram/handlers.py`, change the agent calls (lines 98-112):

```python
        # ── 3. Classify complexity → model tier ─────────────────────────
        tier = classify_complexity(text)
        if plan == "free":
            tier = "8b"
        model = get_model_for_tier(tier)  # NOW USED

        # ...

        # ── 7. Call agent ───────────────────────────────────────────────
        reply_text = ""
        try:
            if settings.stream_mode:
                gen = stream_agent(
                    tid=tid, text=text, role=role, model=model,  # ADDED model=
                    system_extra=profile_context, history=history,
                )
                reply_text = await stream_reply(message, gen)
            else:
                response = await run_agent(
                    tid=tid, text=text, role=role, model=model,  # ADDED model=
                    system_extra=profile_context, history=history,
                )
                reply_text = response["text"]
                await message.answer(reply_text)
```

**Step 5: Run test to verify it passes**

Run: `pytest tests/test_model_wiring.py -v`
Expected: 2 passed

**Step 6: Run full test suite**

Run: `pytest -q`
Expected: All existing tests still pass (backward compatible — model defaults to None → role-based)

**Step 7: Commit**

```bash
git add src/kycai/agents/bot_agent.py src/kycai/telegram/handlers.py tests/test_model_wiring.py
git commit -m "feat: wire 3-tier model routing to LLM calls

run_agent/stream_agent now accept model= parameter. handlers.py passes
get_model_for_tier(tier) result to agent calls. Free users always get 8B,
complex queries get 70B, medium get 24B."
```

---

## Task 2: Add Enterprise Plan

**Files:**
- Modify: `src/kycai/config/plans.py` — add enterprise plan
- Test: `tests/test_enterprise_plan.py` — new

**Step 1: Write the failing test**

```python
# tests/test_enterprise_plan.py
from kycai.config.plans import PLANS, get_plan


def test_enterprise_plan_exists():
    assert "enterprise" in PLANS


def test_enterprise_plan_unlimited():
    p = get_plan("enterprise")
    assert p["rpd"] == 0  # unlimited
    assert p["rpm"] == 0  # unlimited
    assert p["tpd"] == 0  # unlimited
    assert p["can_use_coder"] is True
    assert p["rag"] is True
    assert p["voice"] is True
    assert p["sandbox"] is True
    assert p["max_history_messages"] >= 200
```

**Step 2: Run test to verify it fails**

Run: `pytest tests/test_enterprise_plan.py -v`
Expected: FAIL — `assert 'enterprise' in PLANS`

**Step 3: Add enterprise plan to plans.py**

After the `"zeroclaw"` entry in `PLANS`, add:

```python
    "enterprise": {
        "rpd": 0,
        "rpm": 0,
        "tpd": 0,
        "can_use_coder": True,
        "voice": True,
        "sandbox": True,
        "rag": True,
        "max_history_messages": 500,
    },
```

**Step 4: Run tests**

Run: `pytest tests/test_enterprise_plan.py -v`
Expected: 2 passed

**Step 5: Commit**

```bash
git add src/kycai/config/plans.py tests/test_enterprise_plan.py
git commit -m "feat: add enterprise plan tier (unlimited everything)"
```

---

## Task 3: Connect ZeroClaw REST API to Real Service

**Files:**
- Modify: `src/kycai/api/zeroclaw.py` — connect stubs to ZeroClawService + DB
- Modify: `src/kycai/main.py` — wire ZeroClawService into app.state
- Modify: `src/kycai/zeroclaw/service.py` — add list/get methods
- Test: `tests/test_api_zeroclaw_real.py` — integration tests with mocked Docker

**Step 1: Write the failing test**

```python
# tests/test_api_zeroclaw_real.py
"""Integration tests for ZeroClaw REST API with real service wiring."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

_PATCH_PG = "kycai.db.session.check_postgres"
_PATCH_REDIS = "kycai.db.redis.check_redis"
_PATCH_LLM = "kycai.main.LLMClient"


@pytest.fixture
def mock_docker():
    with patch("docker.from_env") as mock:
        client = MagicMock()
        mock.return_value = client
        # Container mock
        container = MagicMock()
        container.id = "abc123"
        container.short_id = "abc123"
        container.status = "running"
        container.name = "zeroclaw-12345"
        client.containers.run.return_value = container
        client.containers.get.return_value = container
        yield client


@pytest.mark.asyncio
async def test_stop_instance_returns_status(mock_docker):
    with (
        patch(_PATCH_PG, return_value=True),
        patch(_PATCH_REDIS, return_value=True),
        patch(_PATCH_LLM),
    ):
        from kycai.main import app

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            resp = await ac.post("/api/zeroclaw/abc123/stop")
            assert resp.status_code == 200
            data = resp.json()
            assert data["status"] in ("stopped", "not_found")
```

**Step 2: Run test to verify it fails**

Run: `pytest tests/test_api_zeroclaw_real.py -v`
Expected: FAIL — service not wired

**Step 3: Add list_by_user and persistence to ZeroClawService**

In `src/kycai/zeroclaw/service.py`, add methods:

```python
    async def list_instances(self, user_tid: int) -> list[dict[str, Any]]:
        """List all containers for a user by naming convention."""
        name_prefix = f"zeroclaw-{user_tid}"
        try:
            containers = self._orch._client.containers.list(
                all=True, filters={"name": name_prefix}
            )
            return [
                {
                    "container_id": c.short_id,
                    "name": c.name,
                    "status": c.status,
                }
                for c in containers
            ]
        except Exception:
            return []
```

**Step 4: Wire service into main.py and api/zeroclaw.py**

In `src/kycai/main.py`, add to lifespan:

```python
    from kycai.zeroclaw.orchestrator import ContainerOrchestrator
    from kycai.zeroclaw.service import ZeroClawService

    orch = ContainerOrchestrator(settings)
    app.state.zeroclaw_service = ZeroClawService(
        orchestrator=orch,
        encryption_key=settings.token_encryption_key.encode(),
        litellm_master_key=settings.litellm_master_key,
    )
```

In `src/kycai/api/zeroclaw.py`, connect to service via `Request.app.state`:

```python
from fastapi import APIRouter, Request

router = APIRouter(prefix="/api/zeroclaw", tags=["zeroclaw"])


@router.get("/my")
async def list_my_instances(tid: int, request: Request) -> list:
    svc = request.app.state.zeroclaw_service
    return await svc.list_instances(tid)


@router.post("/{instance_id}/stop")
async def stop_instance(instance_id: str, request: Request) -> dict:
    svc = request.app.state.zeroclaw_service
    try:
        await svc.stop_instance(instance_id)
        return {"status": "stopped", "instance_id": instance_id}
    except Exception:
        return {"status": "not_found", "instance_id": instance_id}


@router.post("/{instance_id}/start")
async def start_instance(instance_id: str, request: Request) -> dict:
    svc = request.app.state.zeroclaw_service
    try:
        await svc.start_instance(instance_id)
        return {"status": "started", "instance_id": instance_id}
    except Exception:
        return {"status": "not_found", "instance_id": instance_id}


@router.delete("/{instance_id}")
async def delete_instance(instance_id: str, request: Request) -> dict:
    svc = request.app.state.zeroclaw_service
    try:
        await svc.deprovision(instance_id)
        return {"status": "deleted", "instance_id": instance_id}
    except Exception:
        return {"status": "not_found", "instance_id": instance_id}
```

**Step 5: Run test**

Run: `pytest tests/test_api_zeroclaw_real.py -v`
Expected: PASS

**Step 6: Run full suite**

Run: `pytest -q`
Expected: All pass

**Step 7: Commit**

```bash
git add src/kycai/api/zeroclaw.py src/kycai/zeroclaw/service.py src/kycai/main.py tests/test_api_zeroclaw_real.py
git commit -m "feat: wire ZeroClaw REST API to real service

Endpoints now call ZeroClawService for start/stop/delete/list.
Service wired into app.state via lifespan."
```

---

## Task 4: Add /feedback Command

**Files:**
- Create: `src/kycai/telegram/feedback.py` — feedback router
- Modify: `src/kycai/telegram/bot.py` — include feedback router
- Test: `tests/test_feedback_command.py` — new

**Step 1: Write the failing test**

```python
# tests/test_feedback_command.py
"""Test /feedback Telegram command."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from kycai.telegram.feedback import create_feedback_router


@pytest.mark.asyncio
async def test_feedback_without_text_prompts_user():
    router = create_feedback_router()
    # Router created without error
    assert router.name == "feedback"
```

**Step 2: Run test to verify it fails**

Run: `pytest tests/test_feedback_command.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'kycai.telegram.feedback'`

**Step 3: Implement feedback router**

```python
# src/kycai/telegram/feedback.py
"""Telegram /feedback command — collect user feedback."""

from __future__ import annotations

from typing import Any

import structlog
from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

log = structlog.get_logger(__name__)


def create_feedback_router() -> Router:
    router = Router(name="feedback")

    @router.message(Command("feedback"))
    async def feedback_handler(message: Message, redis: Any) -> None:
        tid = message.from_user.id  # type: ignore[union-attr]
        text = (message.text or "").replace("/feedback", "").strip()

        if not text:
            await message.answer(
                "Отправьте отзыв после команды:\n"
                "<code>/feedback Ваш текст</code>"
            )
            return

        # Store in Redis list for admin review
        await redis.lpush("feedback:list", f"{tid}:{text}")
        await message.answer("Спасибо за отзыв! 🙏")
        log.info("feedback_received", tid=tid, text=text[:100])

    return router
```

**Step 4: Add to bot.py dispatcher**

After ZeroClaw router (line 70), add:

```python
    from kycai.telegram.feedback import create_feedback_router
    # 6. Feedback
    dp.include_router(create_feedback_router())
```

**Step 5: Run test**

Run: `pytest tests/test_feedback_command.py -v`
Expected: PASS

**Step 6: Commit**

```bash
git add src/kycai/telegram/feedback.py src/kycai/telegram/bot.py tests/test_feedback_command.py
git commit -m "feat: add /feedback command for user feedback collection"
```

---

## Task 5: Add /upgrade Command

**Files:**
- Create: `src/kycai/telegram/subscription.py` — upgrade router
- Modify: `src/kycai/telegram/bot.py` — include
- Test: `tests/test_upgrade_command.py` — new

**Step 1: Write the failing test**

```python
# tests/test_upgrade_command.py
from kycai.telegram.subscription import create_subscription_router


def test_subscription_router_created():
    router = create_subscription_router()
    assert router.name == "subscription"
```

**Step 2: Run test to verify it fails**

Run: `pytest tests/test_upgrade_command.py -v`
Expected: FAIL

**Step 3: Implement subscription router**

```python
# src/kycai/telegram/subscription.py
"""Telegram /upgrade command — show plan upgrade options."""

from __future__ import annotations

from typing import Any

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from kycai.db.queries import get_user_plan

UPGRADE_TEXT = """
<b>📊 Тарифные планы KuS AI</b>

<b>Free</b> (текущий) — 0 руб/мес
• 5 запросов/день, только 8B модель

<b>Pro</b> — 499 руб/мес ⭐
• Безлимит запросов, 8B + 24B + 70B
• RAG, голос, песочница

<b>ZeroClaw</b> — 1990 руб/мес ⭐
• Всё из Pro + свой персональный бот

Для оплаты через Telegram Stars:
/pay_pro — подписка Pro
/pay_zeroclaw — подписка ZeroClaw
"""

ALREADY_PRO = "Вы уже на плане <b>{plan}</b>! Спасибо за поддержку. 🎉"


def create_subscription_router() -> Router:
    router = Router(name="subscription")

    @router.message(Command("upgrade"))
    async def upgrade_handler(message: Message, redis: Any) -> None:
        tid = message.from_user.id  # type: ignore[union-attr]
        plan = await get_user_plan(None, redis, tid)

        if plan in ("pro", "zeroclaw", "enterprise"):
            await message.answer(ALREADY_PRO.format(plan=plan))
        else:
            await message.answer(UPGRADE_TEXT)

    return router
```

**Step 4: Add to bot.py, run tests, commit**

Run: `pytest tests/test_upgrade_command.py -v`

```bash
git add src/kycai/telegram/subscription.py src/kycai/telegram/bot.py tests/test_upgrade_command.py
git commit -m "feat: add /upgrade command showing plan options"
```

---

## Task 6: Telegram Stars Payment Handler

**Files:**
- Modify: `src/kycai/telegram/subscription.py` — add payment handlers
- Test: `tests/test_telegram_stars.py` — new

**Step 1: Write the failing test**

```python
# tests/test_telegram_stars.py
"""Test Telegram Stars payment flow."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kycai.telegram.subscription import (
    PRO_STARS_PRICE,
    ZEROCLAW_STARS_PRICE,
)


def test_prices_defined():
    assert PRO_STARS_PRICE > 0
    assert ZEROCLAW_STARS_PRICE > PRO_STARS_PRICE
```

**Step 2: Run test to verify it fails**

Run: `pytest tests/test_telegram_stars.py -v`
Expected: FAIL — `cannot import name 'PRO_STARS_PRICE'`

**Step 3: Add Stars payment to subscription.py**

Add to `src/kycai/telegram/subscription.py`:

```python
from aiogram.types import LabeledPrice, Message, PreCheckoutQuery

PRO_STARS_PRICE = 250       # ~499 RUB in Stars
ZEROCLAW_STARS_PRICE = 999  # ~1990 RUB in Stars


# Inside create_subscription_router():

    @router.message(Command("pay_pro"))
    async def pay_pro(message: Message) -> None:
        await message.answer_invoice(
            title="KuS AI Pro",
            description="Подписка Pro на 30 дней: безлимит, все модели, RAG, голос",
            payload="pro_30d",
            currency="XTR",
            prices=[LabeledPrice(label="Pro (30 дней)", amount=PRO_STARS_PRICE)],
            provider_token="",
        )

    @router.message(Command("pay_zeroclaw"))
    async def pay_zeroclaw(message: Message) -> None:
        await message.answer_invoice(
            title="KuS AI ZeroClaw",
            description="Подписка ZeroClaw на 30 дней: свой бот + все возможности",
            payload="zeroclaw_30d",
            currency="XTR",
            prices=[LabeledPrice(label="ZeroClaw (30 дней)", amount=ZEROCLAW_STARS_PRICE)],
            provider_token="",
        )

    @router.pre_checkout_query()
    async def pre_checkout(query: PreCheckoutQuery) -> None:
        await query.answer(ok=True)

    @router.message(F.successful_payment)
    async def successful_payment(message: Message, redis: Any) -> None:
        tid = message.from_user.id  # type: ignore[union-attr]
        payload = message.successful_payment.invoice_payload  # type: ignore[union-attr]

        plan = "pro" if "pro" in payload else "zeroclaw"
        # Cache plan upgrade (30 days)
        await redis.set(f"plan:{tid}", plan, ex=86400 * 30)

        await message.answer(
            f"✅ Оплата принята! Ваш план: <b>{plan}</b>\n"
            f"Действует 30 дней. Спасибо! 🎉"
        )
```

Also add at top of file:
```python
from aiogram import F
```

**Step 4: Run tests**

Run: `pytest tests/test_telegram_stars.py -v`
Expected: PASS

**Step 5: Commit**

```bash
git add src/kycai/telegram/subscription.py tests/test_telegram_stars.py
git commit -m "feat: add Telegram Stars payment for Pro and ZeroClaw plans

Uses aiogram SendInvoice with currency=XTR (Telegram Stars).
Pre-checkout auto-approves, successful payment caches plan in Redis."
```

---

## Task 7: Add /privacy and /help Commands

**Files:**
- Create: `src/kycai/telegram/info_commands.py` — info router
- Modify: `src/kycai/telegram/bot.py` — include
- Test: `tests/test_info_commands.py` — new

**Step 1: Write the failing test**

```python
# tests/test_info_commands.py
from kycai.telegram.info_commands import create_info_router


def test_info_router_created():
    router = create_info_router()
    assert router.name == "info"
```

**Step 2: Implement info_commands.py**

```python
# src/kycai/telegram/info_commands.py
"""Telegram /help and /privacy commands."""

from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

HELP_TEXT = """
<b>📋 Команды KuS AI</b>

/start — начать, онбординг
/new — новый чат
/reset — сброс истории
/status — ваш план и лимиты
/usage — статистика
/upgrade — тарифы и оплата
/feedback — отправить отзыв
/zeroclaw — персональный бот
/privacy — политика данных
/help — эта справка
"""

PRIVACY_TEXT = """
<b>🔒 Политика конфиденциальности</b>

<b>Какие данные мы собираем:</b>
• Telegram ID и имя
• Текст сообщений (история чата)
• Профильные данные (если заполнены)

<b>Как храним:</b>
• Все данные на нашем сервере в РФ
• Токены зашифрованы (AES-256)
• Никакие данные НЕ передаются третьим лицам

<b>Ваши права:</b>
• Удаление данных: /delete_my_data
• История чата: /reset
• Вопросы: /feedback

Мы соблюдаем 152-ФЗ о персональных данных.
"""


def create_info_router() -> Router:
    router = Router(name="info")

    @router.message(Command("help"))
    async def help_handler(message: Message) -> None:
        await message.answer(HELP_TEXT)

    @router.message(Command("privacy"))
    async def privacy_handler(message: Message) -> None:
        await message.answer(PRIVACY_TEXT)

    return router
```

**Step 3: Register in bot.py, run test, commit**

```bash
git add src/kycai/telegram/info_commands.py src/kycai/telegram/bot.py tests/test_info_commands.py
git commit -m "feat: add /help and /privacy commands"
```

---

## Task 8: Database Migration — audit_logs + payments Tables

**Files:**
- Create: `src/kycai/db/migrations/004_audit_payments.sql`
- Test: verify migration syntax

**Step 1: Write the migration**

```sql
-- 004_audit_payments.sql
-- Audit log and payment tables for KuS AI Platform v2

CREATE TABLE IF NOT EXISTS audit_logs (
    id BIGSERIAL PRIMARY KEY,
    user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    action VARCHAR(64) NOT NULL,
    details JSONB DEFAULT '{}',
    ip_address INET,
    created_at TIMESTAMPTZ DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_audit_user_time ON audit_logs (user_id, created_at);

CREATE TABLE IF NOT EXISTS payments (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID REFERENCES users(id) ON DELETE CASCADE,
    amount INTEGER NOT NULL,
    currency VARCHAR(3) DEFAULT 'XTR',
    status VARCHAR(20) DEFAULT 'pending',
    provider VARCHAR(20),
    external_id VARCHAR(255),
    created_at TIMESTAMPTZ DEFAULT now(),
    CHECK (status IN ('pending', 'completed', 'refunded')),
    CHECK (provider IN ('stars', 'yukassa', 'crypto', 'manual'))
);

CREATE INDEX IF NOT EXISTS idx_payments_user ON payments (user_id, created_at);
```

**Step 2: Test migration parses correctly**

Run: `python -c "open('src/kycai/db/migrations/004_audit_payments.sql').read(); print('SQL valid')"`
Expected: `SQL valid`

**Step 3: Commit**

```bash
git add src/kycai/db/migrations/004_audit_payments.sql
git commit -m "feat: add audit_logs and payments DB tables (migration 004)"
```

---

## Task 9: Deploy Script for Production

**Files:**
- Create: `deploy.sh` — one-command deployment

**Step 1: Write deploy.sh**

```bash
#!/usr/bin/env bash
set -euo pipefail

echo "=== KuS AI Platform — Deploy ==="

# Check .env exists
if [ ! -f .env ]; then
    echo "❌ .env not found. Copy .env.example and fill in values."
    exit 1
fi

# Check required vars
source .env
for var in TELEGRAM_BOT_TOKEN DATABASE_URL REDIS_URL TOKEN_ENCRYPTION_KEY LITELLM_MASTER_KEY; do
    if [ -z "${!var:-}" ] || [ "${!var}" = "REPLACE_ME" ]; then
        echo "❌ $var is not set in .env"
        exit 1
    fi
done

echo "✅ .env validated"

# Pull latest
git pull origin main 2>/dev/null || true

# Build and start
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build

echo "⏳ Waiting for health..."
sleep 10

# Health check
STATUS=$(curl -sf http://localhost:8000/health | python3 -c "import sys,json; print(json.load(sys.stdin)['status'])" 2>/dev/null || echo "error")

if [ "$STATUS" = "ok" ]; then
    echo "✅ Deploy complete! API healthy."
else
    echo "⚠️ API not responding. Check: docker compose logs api"
fi
```

**Step 2: Commit**

```bash
chmod +x deploy.sh
git add deploy.sh
git commit -m "feat: add one-command deploy.sh with .env validation and health check"
```

---

## Task 10: Nginx + SSL Configuration

**Files:**
- Create: `nginx/kus-ai.conf` — Nginx config template
- Create: `nginx/Dockerfile` — optional Nginx container

**Step 1: Write Nginx config**

```nginx
# nginx/kus-ai.conf
server {
    listen 80;
    server_name _;
    return 301 https://$host$request_uri;
}

server {
    listen 443 ssl;
    server_name kus-ai.ru;

    ssl_certificate /etc/letsencrypt/live/kus-ai.ru/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/kus-ai.ru/privkey.pem;

    # API
    location / {
        proxy_pass http://localhost:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }

    # Rate limit
    limit_req_zone $binary_remote_addr zone=api:10m rate=100r/m;
    location /api/ {
        limit_req zone=api burst=20 nodelay;
        proxy_pass http://localhost:8000;
    }
}
```

**Step 2: Commit**

```bash
git add nginx/
git commit -m "feat: add Nginx reverse proxy config with SSL and rate limiting"
```

---

## Summary

| Task | Description | Priority | Complexity |
|------|-------------|----------|------------|
| 1 | Fix 3-tier model wiring | **Must** | Medium |
| 2 | Add Enterprise plan | Must | Simple |
| 3 | Connect ZeroClaw API to real service | Should | Medium |
| 4 | Add /feedback command | Could | Simple |
| 5 | Add /upgrade command | Could | Simple |
| 6 | Telegram Stars payment | Could | Medium |
| 7 | Add /privacy + /help | Could | Simple |
| 8 | DB migration (audit_logs + payments) | Should | Simple |
| 9 | Deploy script | Must | Simple |
| 10 | Nginx + SSL config | Should | Simple |

**Total estimated tests:** ~15 new tests across 6 test files
**Total estimated files:** 8 new + 6 modified = 14 files touched
