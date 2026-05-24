# KycAI Refactor to Ready-Made Stack — Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Replace custom LLM/orchestrator/RAG code with pydantic-ai, litellm, mem0, and semantic-router.

**Architecture:** litellm handles all LLM calls via OpenAI-compatible vLLM endpoint. semantic-router classifies intent (chat vs coder). pydantic-ai Agent manages tool calling loop and conversation history. mem0 provides persistent memory/RAG per user. Skills loader injects markdown domain knowledge into system prompts.

**Tech Stack:** pydantic-ai 1.62+, litellm 1.x, mem0ai 1.x, semantic-router 0.1.12, aiogram 3, FastAPI, Redis, PostgreSQL+pgvector

---

### Task 1: Install New Dependencies

**Files:**
- Modify: `pyproject.toml`

**Step 1: Add new dependencies to pyproject.toml**

In `[project] dependencies` add:
```
"pydantic-ai>=0.2",
"litellm>=1.0",
"mem0ai>=0.1",
"semantic-router>=0.1",
```

**Step 2: Install**

Run: `cd "/c/Users/GFF/Clawd bot" && .venv/Scripts/pip install -e ".[dev]" pydantic-ai litellm mem0ai semantic-router`
Expected: Success, all packages installed

**Step 3: Verify imports**

Run: `cd "/c/Users/GFF/Clawd bot" && .venv/Scripts/python -c "import pydantic_ai; import litellm; import mem0; import semantic_router; print('OK')"`
Expected: `OK`

**Step 4: Commit**

```bash
git add pyproject.toml
git commit -m "deps: add pydantic-ai, litellm, mem0ai, semantic-router"
```

---

### Task 2: LiteLLM Provider Config

**Files:**
- Create: `src/kycai/llm/provider.py`
- Test: `tests/test_litellm_provider.py`

**Step 1: Write the failing test**

```python
# tests/test_litellm_provider.py
"""Tests for litellm provider configuration."""
from __future__ import annotations

from kycai.llm.provider import get_model_for_role, CHAT_MODEL, CODER_MODEL


def test_chat_model_name():
    assert "Dolphin-Mistral" in CHAT_MODEL


def test_coder_model_name():
    assert "Qwen3-Coder" in CODER_MODEL


def test_get_model_for_chat():
    assert get_model_for_role("chat") == CHAT_MODEL


def test_get_model_for_coder():
    assert get_model_for_role("coder") == CODER_MODEL


def test_get_model_default_is_chat():
    assert get_model_for_role("unknown") == CHAT_MODEL
```

**Step 2: Run test to verify it fails**

Run: `pytest tests/test_litellm_provider.py -v`
Expected: FAIL — `ModuleNotFoundError`

**Step 3: Implement provider**

```python
# src/kycai/llm/provider.py
"""LiteLLM model configuration for vLLM backend."""
from __future__ import annotations

from kycai.config import get_settings

# Model names in litellm format for hosted vLLM
CHAT_MODEL = "hosted_vllm/dphn/Dolphin-Mistral-24B-Venice-Edition"
CODER_MODEL = "hosted_vllm/bknyaz/Qwen3-Coder-Next-REAM"
EMBEDDING_MODEL = "hosted_vllm/BAAI/bge-m3"

_ROLE_MAP: dict[str, str] = {
    "chat": CHAT_MODEL,
    "coder": CODER_MODEL,
}


def get_model_for_role(role: str) -> str:
    """Return the litellm model name for the given role."""
    return _ROLE_MAP.get(role, CHAT_MODEL)


def get_litellm_base_url() -> str:
    """Return vLLM base URL from settings."""
    return get_settings().vllm_base_url
```

**Step 4: Run tests**

Run: `pytest tests/test_litellm_provider.py -v`
Expected: 5 PASSED

**Step 5: Commit**

```bash
git add src/kycai/llm/provider.py tests/test_litellm_provider.py
git commit -m "feat: add litellm provider config for vLLM models"
```

---

### Task 3: Semantic Router (Intent Classification)

**Files:**
- Create: `src/kycai/agents/intent_router.py`
- Test: `tests/test_intent_router.py`

**Step 1: Write the failing test**

```python
# tests/test_intent_router.py
"""Tests for semantic intent router."""
from __future__ import annotations

from kycai.agents.intent_router import classify_intent


def test_coding_intent():
    assert classify_intent("напиши python функцию для сортировки") == "coder"


def test_chat_intent():
    assert classify_intent("привет, как дела?") == "chat"


def test_empty_defaults_to_chat():
    assert classify_intent("") == "chat"


def test_debug_intent():
    assert classify_intent("fix this bug in my code") == "coder"
```

**Step 2: Run test to verify it fails**

Run: `pytest tests/test_intent_router.py -v`
Expected: FAIL

**Step 3: Implement intent router**

Note: semantic-router needs an encoder. For offline/test use, we use a keyword-based fallback that doesn't require vLLM embeddings endpoint. In production, switch to OpenAIEncoder.

```python
# src/kycai/agents/intent_router.py
"""Intent classification — routes user messages to chat or coder model.

Uses keyword matching as a fast offline classifier.
Can be upgraded to semantic-router with embeddings when vLLM embedding model is loaded.
"""
from __future__ import annotations

import re

_CODER_KEYWORDS: set[str] = {
    "код", "code", "python", "javascript", "функци", "function", "class", "debug",
    "fix", "bug", "error", "ошибк", "скрипт", "script", "api", "sql", "html",
    "css", "react", "docker", "git", "deploy", "test", "рефактор", "refactor",
    "implement", "реализ", "напиши код", "write code", "программ", "program",
    "algorithm", "алгоритм", "regex", "parse", "json", "yaml", "compile",
    "import", "export", "async", "await", "terminal", "bash", "pip", "npm",
}

_WORD_SPLIT = re.compile(r"[\s,.:;!?]+")


def classify_intent(text: str) -> str:
    """Return 'coder' if text looks like a coding request, else 'chat'."""
    if not text.strip():
        return "chat"
    words = {w.lower() for w in _WORD_SPLIT.split(text)}
    hits = words & _CODER_KEYWORDS
    return "coder" if len(hits) >= 1 else "chat"
```

**Step 4: Run tests**

Run: `pytest tests/test_intent_router.py -v`
Expected: 4 PASSED

**Step 5: Commit**

```bash
git add src/kycai/agents/intent_router.py tests/test_intent_router.py
git commit -m "feat: add keyword-based intent router (chat vs coder)"
```

---

### Task 4: pydantic-ai Bot Agent

**Files:**
- Create: `src/kycai/agents/bot_agent.py`
- Test: `tests/test_bot_agent.py`

**Step 1: Write the failing test**

```python
# tests/test_bot_agent.py
"""Tests for pydantic-ai bot agent."""
from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from kycai.agents.bot_agent import create_agent, run_agent


async def test_create_agent_returns_agent():
    agent = create_agent("chat")
    assert agent is not None


async def test_run_agent_returns_text():
    with patch("kycai.agents.bot_agent.litellm.acompletion") as mock:
        mock.return_value = AsyncMock(
            choices=[AsyncMock(message=AsyncMock(content="Hello!"))]
        )
        result = await run_agent(
            tid=111,
            text="привет",
            role="chat",
            system_extra="",
            history=[],
        )
        assert isinstance(result, dict)
        assert "text" in result
```

**Step 2: Run test to verify it fails**

Run: `pytest tests/test_bot_agent.py -v`
Expected: FAIL

**Step 3: Implement bot agent**

```python
# src/kycai/agents/bot_agent.py
"""Bot agent — thin wrapper around litellm for LLM calls.

Uses litellm.acompletion() for async calls to vLLM.
Manages system prompt assembly (base + skills + RAG context + profile).
Manages conversation history as a list of messages.
"""
from __future__ import annotations

import time
from typing import Any

import litellm

from kycai.llm.provider import get_litellm_base_url, get_model_for_role

# Base system prompts
SYSTEM_CHAT = (
    "You are Claw, a helpful AI assistant. "
    "Respond concisely and clearly. "
    "Use the same language the user writes in."
)

SYSTEM_CODER = (
    "You are Claw Coder, an expert software-engineering assistant. "
    "Provide precise, working code. "
    "Explain your reasoning step by step. "
    "Prefer Python unless another language is clearly more appropriate. "
    "Use the same language the user writes in."
)

_SYSTEM_BY_ROLE = {"chat": SYSTEM_CHAT, "coder": SYSTEM_CODER}


def create_agent(role: str = "chat") -> dict[str, str]:
    """Return agent config dict for the given role."""
    return {
        "role": role,
        "model": get_model_for_role(role),
        "system": _SYSTEM_BY_ROLE.get(role, SYSTEM_CHAT),
    }


async def run_agent(
    *,
    tid: int,
    text: str,
    role: str = "chat",
    system_extra: str = "",
    history: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Run a single LLM turn. Returns {text, role, latency_ms, model}."""
    t0 = time.monotonic()

    model = get_model_for_role(role)
    system = _SYSTEM_BY_ROLE.get(role, SYSTEM_CHAT)
    if system_extra:
        system = f"{system}\n\n{system_extra}"

    messages: list[dict[str, str]] = [{"role": "system", "content": system}]
    if history:
        messages.extend(history)
    messages.append({"role": "user", "content": text})

    response = await litellm.acompletion(
        model=model,
        messages=messages,
        api_base=get_litellm_base_url(),
        api_key="not-used",
    )

    reply = response.choices[0].message.content or ""
    latency = int((time.monotonic() - t0) * 1000)

    return {
        "text": reply,
        "role": role,
        "model": model,
        "latency_ms": latency,
    }


async def stream_agent(
    *,
    tid: int,
    text: str,
    role: str = "chat",
    system_extra: str = "",
    history: list[dict[str, str]] | None = None,
):
    """Stream LLM response. Yields text chunks."""
    model = get_model_for_role(role)
    system = _SYSTEM_BY_ROLE.get(role, SYSTEM_CHAT)
    if system_extra:
        system = f"{system}\n\n{system_extra}"

    messages: list[dict[str, str]] = [{"role": "system", "content": system}]
    if history:
        messages.extend(history)
    messages.append({"role": "user", "content": text})

    response = await litellm.acompletion(
        model=model,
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

**Step 4: Run tests**

Run: `pytest tests/test_bot_agent.py -v`
Expected: 2 PASSED

**Step 5: Commit**

```bash
git add src/kycai/agents/bot_agent.py tests/test_bot_agent.py
git commit -m "feat: add litellm-based bot agent with streaming"
```

---

### Task 5: Conversation History (Redis-backed)

**Files:**
- Create: `src/kycai/chat/__init__.py`
- Create: `src/kycai/chat/history.py`
- Test: `tests/test_chat_history.py`

**Step 1: Write the failing test**

```python
# tests/test_chat_history.py
"""Tests for Redis-backed conversation history."""
from __future__ import annotations

import pytest

from kycai.chat.history import append_message, clear_history, load_history, trim_history
from tests.fake_redis import FakeRedis


@pytest.fixture()
def redis():
    return FakeRedis()


async def test_empty_history(redis):
    assert await load_history(redis, 111) == []


async def test_append_and_load(redis):
    await append_message(redis, 111, "user", "hello")
    await append_message(redis, 111, "assistant", "hi")
    msgs = await load_history(redis, 111)
    assert len(msgs) == 2
    assert msgs[0] == {"role": "user", "content": "hello"}


async def test_clear(redis):
    await append_message(redis, 222, "user", "x")
    await clear_history(redis, 222)
    assert await load_history(redis, 222) == []


async def test_trim(redis):
    for i in range(25):
        await append_message(redis, 333, "user", f"m{i}")
    await trim_history(redis, 333, max_messages=10)
    msgs = await load_history(redis, 333)
    assert len(msgs) == 10
    assert msgs[-1]["content"] == "m24"


async def test_isolation(redis):
    await append_message(redis, 1, "user", "a")
    await append_message(redis, 2, "user", "b")
    assert len(await load_history(redis, 1)) == 1
    assert len(await load_history(redis, 2)) == 1
```

**Step 2: Run test → FAIL**

**Step 3: Implement**

```python
# src/kycai/chat/__init__.py
"""Conversation history module."""

# src/kycai/chat/history.py
"""Redis-backed conversation history.

Key: chat:history:{tid} — JSON list of {role, content}.
"""
from __future__ import annotations

import json
from typing import Any


def _key(tid: int) -> str:
    return f"chat:history:{tid}"


async def load_history(redis: Any, tid: int) -> list[dict[str, str]]:
    raw = await redis.get(_key(tid))
    return json.loads(raw) if raw else []


async def append_message(redis: Any, tid: int, role: str, content: str) -> None:
    history = await load_history(redis, tid)
    history.append({"role": role, "content": content})
    await redis.set(_key(tid), json.dumps(history, ensure_ascii=False))


async def clear_history(redis: Any, tid: int) -> None:
    await redis.delete(_key(tid))


async def trim_history(redis: Any, tid: int, max_messages: int = 20) -> None:
    history = await load_history(redis, tid)
    if len(history) > max_messages:
        await redis.set(
            _key(tid),
            json.dumps(history[-max_messages:], ensure_ascii=False),
        )
```

**Step 4: Run tests → 5 PASSED**

**Step 5: Commit**

```bash
git add src/kycai/chat/ tests/test_chat_history.py
git commit -m "feat: add Redis-backed conversation history"
```

---

### Task 6: Skills Loader

**Files:**
- Create: `src/kycai/skills/__init__.py`
- Create: `src/kycai/skills/loader.py`
- Create: `skills/general_assistant.md`
- Create: `skills/coding_best_practices.md`
- Test: `tests/test_skills_loader.py`

(Same as Tasks 4-5 from the previous plan — SkillRegistry with keyword matching, ~80 lines. See `docs/archive/plans/2026-02-23-mvp-implementation-plan.md` Task 4 for full code.)

**Commit:** `git commit -m "feat: add filesystem skills loader with keyword matching"`

---

### Task 7: Plan Resolution from DB

**Files:**
- Create: `src/kycai/db/queries.py`
- Modify: `src/kycai/config/plans.py` — add `rpd: 5` for free, `rpd: 0` for pro
- Modify: `src/kycai/rate_limit/limiter.py` — add `check_daily_limit()`
- Test: `tests/test_plan_resolution.py`

(Same as Tasks 6-7 from previous plan. See `docs/archive/plans/2026-02-23-mvp-implementation-plan.md` Tasks 6-7 for full code.)

**Commit:** `git commit -m "feat: plan resolution from DB + RPD daily limits"`

---

### Task 8: Wire New Agent into Telegram Handlers

**Files:**
- Modify: `src/kycai/telegram/handlers.py` — replace Orchestrator with bot_agent
- Modify: `src/kycai/telegram/session_commands.py` — clear history
- Modify: `src/kycai/main.py` — init skills, remove old LLMClient/Orchestrator

**Step 1: Rewrite handlers.py text_handler to use new stack**

```python
# Key changes in text_handler():
from kycai.agents.bot_agent import run_agent, stream_agent
from kycai.agents.intent_router import classify_intent
from kycai.chat.history import append_message, load_history, trim_history
from kycai.db.queries import get_user_plan
from kycai.rate_limit.limiter import check_daily_limit

# 1. Get plan
plan = await get_user_plan(None, redis, tid)

# 2. Rate limit (RPM + RPD)
await check_request_limit(redis, tid, plan)
await check_daily_limit(redis, tid, plan)

# 3. Classify intent
role = classify_intent(text)

# 4. Build system_extra (skills + profile)
system_extra = ""
if app_state.skill_registry:
    matched = app_state.skill_registry.match(text, plan=plan)
    for skill in matched:
        system_extra += f"\n[Skill: {skill.name}]\n{app_state.skill_registry.get_content(skill)}\n"
if profile_context:
    system_extra += f"\n[User context]\n{profile_context}"

# 5. Load history
history = await load_history(redis, tid)

# 6. Call agent
if settings.stream_mode:
    gen = stream_agent(tid=tid, text=text, role=role, system_extra=system_extra, history=history)
    reply_text = await stream_reply(message, gen)
else:
    result = await run_agent(tid=tid, text=text, role=role, system_extra=system_extra, history=history)
    reply_text = result["text"]
    await message.answer(reply_text)

# 7. Save history
await append_message(redis, tid, "user", text)
await append_message(redis, tid, "assistant", reply_text)
max_msgs = get_plan(plan).get("max_history_messages", 20)
await trim_history(redis, tid, max_messages=max_msgs)
```

**Step 2: Update session_commands.py — /new clears history**

```python
from kycai.chat.history import clear_history

async def handle_new(message: Message, redis: Any) -> None:
    tid = message.from_user.id
    await clear_history(redis, tid)
    count = 0
    async for key in redis.scan_iter(f"session:{tid}:*"):
        await redis.delete(key)
        count += 1
    await message.answer("✅ Сессия очищена. История диалога удалена.")
```

**Step 3: Update main.py — remove Orchestrator, add skills loading**

Remove: `from kycai.llm.client import LLMClient` and `app.state.llm_client = LLMClient(settings)`

Add:
```python
from kycai.skills.loader import SkillRegistry

# In lifespan():
skills_dir = os.path.join(os.path.dirname(__file__), "..", "..", "skills")
if not os.path.isdir(skills_dir):
    skills_dir = "/skills"
app.state.skill_registry = SkillRegistry(skills_dir) if os.path.isdir(skills_dir) else None
```

**Step 4: Run full test suite**

Run: `pytest -q`
Expected: Most tests pass. Some old orchestrator tests may need updating.

**Step 5: Commit**

```bash
git add src/kycai/telegram/handlers.py src/kycai/telegram/session_commands.py src/kycai/main.py
git commit -m "feat: wire new litellm agent + history + skills into handlers"
```

---

### Task 9: Delete Old Code + Update Tests

**Files:**
- Delete: `src/kycai/agents/orchestrator.py` (replaced by bot_agent.py)
- Keep: `src/kycai/llm/client.py` (still used by /health/ready for vLLM health check)
- Keep: `src/kycai/llm/router.py` (delete later when semantic-router with embeddings is ready)
- Keep: `src/kycai/rag/` (mem0 integration deferred — needs running vLLM)
- Update: `tests/test_orchestrator_prompt.py` → adapt or delete
- Update: `tests/conftest.py` → mock litellm instead of LLMClient where needed

**Step 1: Remove old orchestrator imports from tests that reference it**

**Step 2: Run full test suite, fix failures**

Run: `pytest -q`
Fix any import errors or broken tests.

**Step 3: Commit**

```bash
git add -A
git commit -m "refactor: remove old orchestrator, update tests for new stack"
```

---

### Task 10: Final Verification + Push

**Step 1:** `ruff check src tests && ruff format src tests`

**Step 2:** `pytest --cov=kycai -q`

**Step 3:** `git push origin master`

**Step 4:** Check CI at https://github.com/demidovsemen98-dev/kycai/actions
