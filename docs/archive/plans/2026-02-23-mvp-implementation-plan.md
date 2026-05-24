# KycAI MVP Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Make KycAI a stateful, skill-aware assistant with real RAG and plan-based rate limits.

**Architecture:** Four independent modules wired into the existing orchestrator. Each module is testable in isolation before integration. Redis stores conversation history and plan cache. Filesystem stores skill markdown files. vLLM serves embeddings via `/v1/embeddings`. PostgreSQL holds user plans.

**Tech Stack:** Python 3.12, FastAPI, aiogram, Redis (aioredis), SQLAlchemy async, pgvector, vLLM OpenAI-compatible API, pytest + FakeRedis.

---

## Task 1: Conversation History — Core Module

**Files:**
- Create: `src/kycai/chat/__init__.py`
- Create: `src/kycai/chat/history.py`
- Test: `tests/test_chat_history.py`

**Step 1: Write failing tests for history module**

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
    msgs = await load_history(redis, 111)
    assert msgs == []


async def test_append_and_load(redis):
    await append_message(redis, 111, "user", "hello")
    await append_message(redis, 111, "assistant", "hi there")
    msgs = await load_history(redis, 111)
    assert len(msgs) == 2
    assert msgs[0]["role"] == "user"
    assert msgs[0]["content"] == "hello"
    assert msgs[1]["role"] == "assistant"
    assert msgs[1]["content"] == "hi there"


async def test_clear_history(redis):
    await append_message(redis, 222, "user", "test")
    await clear_history(redis, 222)
    msgs = await load_history(redis, 222)
    assert msgs == []


async def test_trim_history_keeps_limit(redis):
    for i in range(30):
        await append_message(redis, 333, "user", f"msg-{i}")
    await trim_history(redis, 333, max_messages=10)
    msgs = await load_history(redis, 333)
    assert len(msgs) == 10
    assert msgs[0]["content"] == "msg-20"  # oldest kept
    assert msgs[-1]["content"] == "msg-29"  # newest


async def test_isolation_between_users(redis):
    await append_message(redis, 100, "user", "user100")
    await append_message(redis, 200, "user", "user200")
    msgs_100 = await load_history(redis, 100)
    msgs_200 = await load_history(redis, 200)
    assert len(msgs_100) == 1
    assert msgs_100[0]["content"] == "user100"
    assert len(msgs_200) == 1
    assert msgs_200[0]["content"] == "user200"
```

**Step 2: Run tests to verify they fail**

Run: `pytest tests/test_chat_history.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'kycai.chat'`

**Step 3: Implement history module**

```python
# src/kycai/chat/__init__.py
"""Conversation history module."""
```

```python
# src/kycai/chat/history.py
"""Redis-backed conversation history.

Key schema: chat:history:{tid} — JSON-encoded list of {role, content}.
"""
from __future__ import annotations

import json
from typing import Any

_KEY_PREFIX = "chat:history"


def _key(tid: int) -> str:
    return f"{_KEY_PREFIX}:{tid}"


async def load_history(redis: Any, tid: int) -> list[dict[str, str]]:
    """Return the conversation history for *tid* as a list of messages."""
    raw = await redis.get(_key(tid))
    if raw is None:
        return []
    return json.loads(raw)


async def append_message(redis: Any, tid: int, role: str, content: str) -> None:
    """Append a single message to the conversation history."""
    history = await load_history(redis, tid)
    history.append({"role": role, "content": content})
    await redis.set(_key(tid), json.dumps(history, ensure_ascii=False))


async def clear_history(redis: Any, tid: int) -> None:
    """Delete the entire conversation history for *tid*."""
    await redis.delete(_key(tid))


async def trim_history(redis: Any, tid: int, max_messages: int = 20) -> None:
    """Keep only the last *max_messages* in history."""
    history = await load_history(redis, tid)
    if len(history) > max_messages:
        history = history[-max_messages:]
        await redis.set(_key(tid), json.dumps(history, ensure_ascii=False))
```

**Step 4: Run tests to verify they pass**

Run: `pytest tests/test_chat_history.py -v`
Expected: 5 PASSED

**Step 5: Commit**

```bash
git add src/kycai/chat/ tests/test_chat_history.py
git commit -m "feat: add Redis-backed conversation history module"
```

---

## Task 2: Conversation History — Wire into Orchestrator

**Files:**
- Modify: `src/kycai/agents/orchestrator.py`
- Test: `tests/test_orchestrator_history.py`

**Step 1: Write failing test for history in orchestrator**

```python
# tests/test_orchestrator_history.py
"""Tests for orchestrator conversation history integration."""
from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from kycai.agents.orchestrator import Orchestrator
from tests.fake_redis import FakeRedis


def _mock_client(reply: str = "bot reply") -> MagicMock:
    client = MagicMock()
    client.chat = AsyncMock(return_value=reply)
    return client


@pytest.fixture()
def redis():
    return FakeRedis()


async def test_handle_text_saves_history(redis):
    client = _mock_client("I can help!")
    orch = Orchestrator(client=client)

    await orch.handle_text(111, None, "help me", redis=redis)

    raw = await redis.get("chat:history:111")
    history = json.loads(raw)
    assert len(history) == 2
    assert history[0] == {"role": "user", "content": "help me"}
    assert history[1] == {"role": "assistant", "content": "I can help!"}


async def test_handle_text_sends_history_to_llm(redis):
    # Pre-seed history
    await redis.set(
        "chat:history:111",
        json.dumps([
            {"role": "user", "content": "previous question"},
            {"role": "assistant", "content": "previous answer"},
        ]),
    )

    client = _mock_client("new answer")
    orch = Orchestrator(client=client)

    await orch.handle_text(111, None, "follow up", redis=redis)

    # Check that LLM received history + new message
    call_args = client.chat.call_args
    messages = call_args[0][0]
    assert messages[0]["role"] == "system"
    assert messages[1] == {"role": "user", "content": "previous question"}
    assert messages[2] == {"role": "assistant", "content": "previous answer"}
    assert messages[3] == {"role": "user", "content": "follow up"}


async def test_handle_text_without_redis_works():
    """Backwards compat: redis=None means no history."""
    client = _mock_client("reply")
    orch = Orchestrator(client=client)

    resp = await orch.handle_text(111, None, "hello", redis=None)
    assert resp.text == "reply"
```

**Step 2: Run tests to verify they fail**

Run: `pytest tests/test_orchestrator_history.py -v`
Expected: FAIL — `TypeError: handle_text() got an unexpected keyword argument 'redis'`

**Step 3: Modify orchestrator to support history**

Modify `src/kycai/agents/orchestrator.py`:

- Add `redis` parameter (default `None`) to `handle_text()` and `stream_text()`
- Before LLM call: load history, prepend to messages
- After LLM call: append user + assistant messages, trim

```python
# Changes to handle_text() signature:
async def handle_text(
    self,
    tid: int,
    user_id: uuid.UUID | None,
    text: str,
    *,
    plan: str = "free",
    profile_context: str = "",
    redis: Any = None,
) -> BotResponse:
```

Inside `handle_text()`, after building `system` prompt and before calling LLM:

```python
from kycai.chat.history import append_message, load_history, trim_history
from kycai.config.plans import get_plan

# Load history
history: list[dict[str, str]] = []
if redis is not None:
    history = await load_history(redis, tid)

messages: list[dict[str, Any]] = [
    {"role": "system", "content": system},
    *history,
    {"role": "user", "content": text},
]
```

After getting reply, save to history:

```python
if redis is not None:
    await append_message(redis, tid, "user", text)
    await append_message(redis, tid, "assistant", reply)
    max_msgs = get_plan(plan).get("max_history_messages", 20)
    await trim_history(redis, tid, max_messages=max_msgs)
```

Same pattern for `stream_text()` — collect full response, then save.

**Step 4: Run all tests**

Run: `pytest tests/test_orchestrator_history.py tests/test_orchestrator_prompt.py -v`
Expected: ALL PASS (new + existing)

**Step 5: Commit**

```bash
git add src/kycai/agents/orchestrator.py tests/test_orchestrator_history.py
git commit -m "feat: wire conversation history into orchestrator"
```

---

## Task 3: Conversation History — Wire into Handlers

**Files:**
- Modify: `src/kycai/telegram/handlers.py:55,75,78`
- Modify: `src/kycai/telegram/session_commands.py:56-63`

**Step 1: Update handlers.py to pass redis to orchestrator**

In `text_handler()`, change orchestrator calls to pass `redis=redis`:

```python
# Line 75 — streaming
gen = orchestrator.stream_text(tid, None, text, profile_context=profile_context, redis=redis)

# Line 78 — batch
response = await orchestrator.handle_text(
    tid, None, text, profile_context=profile_context, redis=redis,
)
```

**Step 2: Update /new handler to also clear history key**

In `session_commands.py`, `handle_new()` — add explicit history clear:

```python
from kycai.chat.history import clear_history

async def handle_new(message: Message, redis: Any) -> None:
    tid: int = message.from_user.id
    # Clear conversation history
    await clear_history(redis, tid)
    # Clear legacy session keys
    count = 0
    async for key in redis.scan_iter(f"session:{tid}:*"):
        await redis.delete(key)
        count += 1
    await message.answer(f"✅ Сессия очищена. История диалога удалена.")
```

**Step 3: Run full test suite**

Run: `pytest -q`
Expected: All 157+ tests PASS (no regressions)

**Step 4: Commit**

```bash
git add src/kycai/telegram/handlers.py src/kycai/telegram/session_commands.py
git commit -m "feat: wire conversation history into telegram handlers"
```

---

## Task 4: Skills Loader — Core Module

**Files:**
- Create: `src/kycai/skills/__init__.py`
- Create: `src/kycai/skills/loader.py`
- Create: `skills/general_assistant.md`
- Create: `skills/coding_best_practices.md`
- Test: `tests/test_skills_loader.py`

**Step 1: Write failing tests**

```python
# tests/test_skills_loader.py
"""Tests for filesystem skills loader."""
from __future__ import annotations

import os
import tempfile

import pytest

from kycai.skills.loader import SkillMeta, SkillRegistry


@pytest.fixture()
def skills_dir():
    """Create a temp dir with sample skill files."""
    with tempfile.TemporaryDirectory() as d:
        # Skill 1
        with open(os.path.join(d, "trading.md"), "w", encoding="utf-8") as f:
            f.write(
                "---\n"
                "name: trading-analysis\n"
                "description: Analyze charts and market data\n"
                "keywords: [trading, crypto, chart, market, price]\n"
                "tier: pro\n"
                "---\n"
                "# Trading Analysis\n"
                "When user asks about prices, use technical analysis.\n"
            )
        # Skill 2
        with open(os.path.join(d, "coding.md"), "w", encoding="utf-8") as f:
            f.write(
                "---\n"
                "name: coding\n"
                "description: Python coding best practices\n"
                "keywords: [python, code, programming, debug, fix]\n"
                "tier: free\n"
                "---\n"
                "# Coding\n"
                "Help with Python code.\n"
            )
        # Not a markdown file — should be ignored
        with open(os.path.join(d, "notes.txt"), "w") as f:
            f.write("ignore me")
        yield d


def test_load_skills(skills_dir):
    registry = SkillRegistry(skills_dir)
    assert len(registry.skills) == 2
    names = {s.name for s in registry.skills}
    assert names == {"trading-analysis", "coding"}


def test_match_skills_by_keyword(skills_dir):
    registry = SkillRegistry(skills_dir)
    matched = registry.match("напиши python код для парсинга")
    assert len(matched) >= 1
    assert any(s.name == "coding" for s in matched)


def test_match_skills_no_match(skills_dir):
    registry = SkillRegistry(skills_dir)
    matched = registry.match("какая погода сегодня")
    assert matched == []


def test_match_skills_limit(skills_dir):
    registry = SkillRegistry(skills_dir)
    matched = registry.match("crypto python chart code price trading", max_skills=1)
    assert len(matched) == 1


def test_get_skill_content(skills_dir):
    registry = SkillRegistry(skills_dir)
    matched = registry.match("python code")
    assert len(matched) >= 1
    content = registry.get_content(matched[0])
    assert "# Coding" in content
    assert "Help with Python code." in content


def test_skill_tier_filtering(skills_dir):
    registry = SkillRegistry(skills_dir)
    matched = registry.match("crypto chart price", plan="free")
    # trading-analysis is tier: pro, should be excluded for free plan
    assert all(s.name != "trading-analysis" for s in matched)


def test_skill_meta_fields(skills_dir):
    registry = SkillRegistry(skills_dir)
    trading = next(s for s in registry.skills if s.name == "trading-analysis")
    assert trading.tier == "pro"
    assert "chart" in trading.keywords
    assert trading.description == "Analyze charts and market data"
```

**Step 2: Run tests to verify they fail**

Run: `pytest tests/test_skills_loader.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'kycai.skills'`

**Step 3: Implement skills loader**

```python
# src/kycai/skills/__init__.py
"""Skills module — markdown-based domain knowledge injection."""
```

```python
# src/kycai/skills/loader.py
"""Filesystem skills loader with keyword matching.

Skills are markdown files in a directory with YAML frontmatter:
  ---
  name: skill-name
  description: Short description
  keywords: [word1, word2]
  tier: free  # or "pro"
  ---
  # Skill Content
  ...
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field


@dataclass
class SkillMeta:
    """Parsed skill metadata from frontmatter."""

    name: str
    description: str
    keywords: list[str]
    tier: str
    filepath: str


class SkillRegistry:
    """Load and match skills from a directory of markdown files."""

    def __init__(self, skills_dir: str) -> None:
        self._dir = skills_dir
        self.skills: list[SkillMeta] = []
        self._load_all()

    def _load_all(self) -> None:
        if not os.path.isdir(self._dir):
            return
        for fname in sorted(os.listdir(self._dir)):
            if not fname.endswith(".md"):
                continue
            path = os.path.join(self._dir, fname)
            meta = self._parse_frontmatter(path)
            if meta is not None:
                self.skills.append(meta)

    def _parse_frontmatter(self, filepath: str) -> SkillMeta | None:
        with open(filepath, encoding="utf-8") as f:
            text = f.read()

        # Extract YAML between first two --- lines
        match = re.match(r"^---\s*\n(.*?)\n---\s*\n", text, re.DOTALL)
        if not match:
            return None

        raw = match.group(1)
        # Simple YAML parsing (no PyYAML dependency)
        name = self._extract_field(raw, "name") or os.path.splitext(os.path.basename(filepath))[0]
        description = self._extract_field(raw, "description") or ""
        keywords = self._extract_list(raw, "keywords")
        tier = self._extract_field(raw, "tier") or "free"

        return SkillMeta(
            name=name,
            description=description,
            keywords=keywords,
            tier=tier,
            filepath=filepath,
        )

    @staticmethod
    def _extract_field(raw: str, field_name: str) -> str | None:
        m = re.search(rf"^{field_name}:\s*(.+)$", raw, re.MULTILINE)
        if m:
            return m.group(1).strip().strip("\"'")
        return None

    @staticmethod
    def _extract_list(raw: str, field_name: str) -> list[str]:
        m = re.search(rf"^{field_name}:\s*\[(.+?)\]", raw, re.MULTILINE)
        if m:
            return [item.strip().strip("\"'") for item in m.group(1).split(",")]
        return []

    def match(
        self,
        message: str,
        *,
        plan: str = "pro",
        max_skills: int = 2,
    ) -> list[SkillMeta]:
        """Return skills whose keywords match words in *message*."""
        words = set(message.lower().split())
        scored: list[tuple[int, SkillMeta]] = []

        for skill in self.skills:
            # Filter by tier
            if skill.tier == "pro" and plan == "free":
                continue
            hits = sum(1 for kw in skill.keywords if kw.lower() in words)
            if hits > 0:
                scored.append((hits, skill))

        scored.sort(key=lambda x: x[0], reverse=True)
        return [s for _, s in scored[:max_skills]]

    def get_content(self, skill: SkillMeta) -> str:
        """Return the body of a skill file (everything after frontmatter)."""
        with open(skill.filepath, encoding="utf-8") as f:
            text = f.read()
        # Strip frontmatter
        match = re.match(r"^---\s*\n.*?\n---\s*\n", text, re.DOTALL)
        if match:
            return text[match.end():]
        return text
```

**Step 4: Create example skill files**

```markdown
<!-- skills/general_assistant.md -->
---
name: general-assistant
description: General helpful assistant behavior
keywords: [help, question, explain, what, how, why, tell]
tier: free
---
# General Assistant

## Use When
User asks general questions, needs explanations, or wants help understanding something.

## Behavior
- Be concise and helpful
- Use the same language as the user
- Provide step-by-step explanations when needed
- If unsure, say so honestly
```

```markdown
<!-- skills/coding_best_practices.md -->
---
name: coding-best-practices
description: Python coding help and best practices
keywords: [python, code, programming, debug, fix, function, class, error, bug, script]
tier: free
---
# Coding Best Practices

## Use When
User asks for code help, debugging, or programming advice.

## Guidelines
- Write clean, readable Python code
- Follow PEP 8 conventions
- Include type hints
- Add error handling where appropriate
- Prefer standard library solutions
- Explain what the code does
```

**Step 5: Run tests to verify they pass**

Run: `pytest tests/test_skills_loader.py -v`
Expected: 8 PASSED

**Step 6: Commit**

```bash
git add src/kycai/skills/ tests/test_skills_loader.py skills/general_assistant.md skills/coding_best_practices.md
git commit -m "feat: add filesystem skills loader with keyword matching"
```

---

## Task 5: Skills Loader — Wire into Orchestrator

**Files:**
- Modify: `src/kycai/agents/orchestrator.py`
- Modify: `src/kycai/main.py`
- Test: `tests/test_orchestrator_skills.py`

**Step 1: Write failing test**

```python
# tests/test_orchestrator_skills.py
"""Tests for skill injection into orchestrator system prompt."""
from __future__ import annotations

import os
import tempfile
from unittest.mock import AsyncMock, MagicMock

import pytest

from kycai.agents.orchestrator import Orchestrator
from kycai.skills.loader import SkillRegistry


@pytest.fixture()
def skill_registry():
    with tempfile.TemporaryDirectory() as d:
        with open(os.path.join(d, "coding.md"), "w", encoding="utf-8") as f:
            f.write(
                "---\n"
                "name: coding\n"
                "description: Help with code\n"
                "keywords: [python, code]\n"
                "tier: free\n"
                "---\n"
                "# Coding Skill\n"
                "Write clean Python code.\n"
            )
        yield SkillRegistry(d)


def _mock_client(reply: str = "done") -> MagicMock:
    client = MagicMock()
    client.chat = AsyncMock(return_value=reply)
    return client


async def test_skill_injected_into_system_prompt(skill_registry):
    client = _mock_client()
    orch = Orchestrator(client=client, skill_registry=skill_registry)

    await orch.handle_text(111, None, "напиши python код")

    messages = client.chat.call_args[0][0]
    system = messages[0]["content"]
    assert "Coding Skill" in system
    assert "Write clean Python code." in system


async def test_no_skill_registry_works():
    """Backwards compat: no registry means no skill injection."""
    client = _mock_client()
    orch = Orchestrator(client=client)

    resp = await orch.handle_text(111, None, "hello")
    assert resp.text == "done"
```

**Step 2: Run tests to verify they fail**

Run: `pytest tests/test_orchestrator_skills.py -v`
Expected: FAIL — `TypeError: Orchestrator.__init__() got an unexpected keyword argument 'skill_registry'`

**Step 3: Modify orchestrator**

Add `skill_registry` parameter to `Orchestrator.__init__()`:

```python
def __init__(
    self,
    client: LLMClient | None = None,
    skill_registry: SkillRegistry | None = None,
) -> None:
    self._client = client or LLMClient()
    self._skills = skill_registry
```

In `handle_text()` and `stream_text()`, after building base system prompt:

```python
# Inject matched skills
if self._skills is not None:
    matched = self._skills.match(text, plan=plan)
    for skill in matched:
        skill_content = self._skills.get_content(skill)
        system = f"{system}\n\n[Skill: {skill.name}]\n{skill_content}"
```

**Step 4: Run all orchestrator tests**

Run: `pytest tests/test_orchestrator_skills.py tests/test_orchestrator_prompt.py tests/test_orchestrator_history.py -v`
Expected: ALL PASS

**Step 5: Modify main.py to load SkillRegistry on startup**

In `lifespan()`, after creating LLMClient:

```python
from kycai.skills.loader import SkillRegistry

# Load skills registry
skills_dir = os.path.join(os.path.dirname(__file__), "..", "..", "skills")
if not os.path.isdir(skills_dir):
    skills_dir = "/skills"  # Docker mount
app.state.skill_registry = SkillRegistry(skills_dir) if os.path.isdir(skills_dir) else None
logger.info("skills_loaded", count=len(app.state.skill_registry.skills) if app.state.skill_registry else 0)
```

**Step 6: Commit**

```bash
git add src/kycai/agents/orchestrator.py src/kycai/main.py tests/test_orchestrator_skills.py
git commit -m "feat: wire skills loader into orchestrator and app startup"
```

---

## Task 6: Plan Resolution from DB

**Files:**
- Create: `src/kycai/db/queries.py`
- Test: `tests/test_plan_resolution.py`

**Step 1: Write failing tests**

```python
# tests/test_plan_resolution.py
"""Tests for user plan resolution with Redis cache."""
from __future__ import annotations

import pytest

from kycai.db.queries import get_user_plan, invalidate_plan_cache
from tests.fake_redis import FakeRedis


@pytest.fixture()
def redis():
    return FakeRedis()


async def test_get_plan_returns_free_by_default(redis):
    """No DB session and no cache → default 'free'."""
    plan = await get_user_plan(None, redis, 12345)
    assert plan == "free"


async def test_get_plan_caches_in_redis(redis):
    """After first call, plan is cached in Redis."""
    await get_user_plan(None, redis, 12345)
    cached = await redis.get("plan:12345")
    assert cached == "free"


async def test_get_plan_reads_cache(redis):
    """If cache exists, return cached value without DB."""
    await redis.set("plan:999", "pro")
    plan = await get_user_plan(None, redis, 999)
    assert plan == "pro"


async def test_invalidate_cache(redis):
    await redis.set("plan:123", "pro")
    await invalidate_plan_cache(redis, 123)
    cached = await redis.get("plan:123")
    assert cached is None
```

**Step 2: Run tests to verify they fail**

Run: `pytest tests/test_plan_resolution.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'kycai.db.queries'`

**Step 3: Implement plan resolution**

```python
# src/kycai/db/queries.py
"""Database query helpers for user data."""
from __future__ import annotations

from typing import Any

_PLAN_CACHE_TTL: int = 300  # 5 minutes


async def get_user_plan(
    session: Any | None,
    redis: Any,
    telegram_id: int,
) -> str:
    """Return the plan name for *telegram_id*. Checks Redis cache first.

    If no DB session is available, returns cached value or 'free'.
    """
    cache_key = f"plan:{telegram_id}"

    # 1. Check cache
    cached = await redis.get(cache_key)
    if cached is not None:
        return cached if isinstance(cached, str) else cached.decode()

    # 2. Query DB if session available
    plan = "free"
    if session is not None:
        import sqlalchemy as sa

        from kycai.db.models import User

        result = await session.execute(
            sa.select(User.plan).where(User.telegram_id == telegram_id)
        )
        row = result.scalar_one_or_none()
        if row is not None:
            plan = str(row)

    # 3. Cache result
    await redis.set(cache_key, plan, ex=_PLAN_CACHE_TTL)
    return plan


async def invalidate_plan_cache(redis: Any, telegram_id: int) -> None:
    """Remove cached plan for *telegram_id*."""
    await redis.delete(f"plan:{telegram_id}")
```

**Step 4: Run tests**

Run: `pytest tests/test_plan_resolution.py -v`
Expected: 4 PASSED

**Step 5: Commit**

```bash
git add src/kycai/db/queries.py tests/test_plan_resolution.py
git commit -m "feat: add plan resolution from DB with Redis cache"
```

---

## Task 7: Plan Resolution — Wire into Handlers

**Files:**
- Modify: `src/kycai/telegram/handlers.py:55,97`
- Modify: `src/kycai/telegram/session_commands.py:70,78`
- Modify: `src/kycai/config/plans.py`

**Step 1: Update plans.py with vision quotas**

```python
# Replace current PLANS dict:
PLANS: dict[str, dict[str, Any]] = {
    "free": {
        "rpd": 5,           # 5 requests per day
        "rpm": 10,           # 10 requests per minute (burst protection)
        "tpd": 50_000,
        "can_use_coder": False,
        "voice": False,
        "sandbox": False,
        "rag": False,
        "max_history_messages": 20,
    },
    "pro": {
        "rpd": 0,            # 0 = unlimited
        "rpm": 60,
        "tpd": 500_000,
        "can_use_coder": True,
        "voice": True,
        "sandbox": True,
        "rag": True,
        "max_history_messages": 50,
    },
}
```

**Step 2: Add RPD check to limiter**

Add to `src/kycai/rate_limit/limiter.py`:

```python
_RPD_TTL: int = 86_400  # 24 hours

async def check_daily_limit(redis: Any, tid: int, plan: str, cost: int = 1) -> None:
    """Raise RateLimitError if the daily request quota is exceeded."""
    cfg = get_plan(plan)
    limit: int = cfg.get("rpd", 0)
    if limit == 0:  # unlimited
        return
    key = f"rate:rpd:{tid}"
    val = await _incrby_with_ttl(redis, key, cost, _RPD_TTL)
    if val > limit:
        ttl = await redis.ttl(key)
        raise RateLimitError(
            f"Превышен дневной лимит запросов: {val - cost}/{limit}. "
            f"Сброс через {ttl // 3600} ч {(ttl % 3600) // 60} мин."
        )
```

**Step 3: Replace hardcoded `"free"` in handlers.py**

```python
# At top of text_handler(), after getting tid:
from kycai.db.queries import get_user_plan

plan = await get_user_plan(None, redis, tid)

# Line 55: replace "free" with plan
await check_request_limit(redis, tid, plan)

# Add daily limit check after RPM check:
from kycai.rate_limit.limiter import check_daily_limit
await check_daily_limit(redis, tid, plan)

# Line 97: replace "free" with plan
await check_token_limit(redis, tid, plan, _estimate_tokens(reply_text))
```

**Step 4: Replace hardcoded `"free"` in session_commands.py**

```python
from kycai.db.queries import get_user_plan

async def handle_status(message: Message, redis: Any) -> None:
    tid = message.from_user.id
    usage = await get_usage(redis, tid)
    plan = await get_user_plan(None, redis, tid)  # was: plan = "free"
    await message.answer(_format_status(plan, usage))

async def handle_usage(message: Message, redis: Any) -> None:
    tid = message.from_user.id
    usage = await get_usage(redis, tid)
    plan = await get_user_plan(None, redis, tid)  # was: plan = "free"
    await message.answer(_format_usage(plan, usage))
```

**Step 5: Run full test suite**

Run: `pytest -q`
Expected: All tests PASS

**Step 6: Commit**

```bash
git add src/kycai/config/plans.py src/kycai/rate_limit/limiter.py \
  src/kycai/telegram/handlers.py src/kycai/telegram/session_commands.py
git commit -m "feat: wire plan resolution into handlers and add RPD limit"
```

---

## Task 8: Real Embedder (vLLM-based)

**Files:**
- Modify: `src/kycai/rag/embedder.py`
- Modify: `src/kycai/config/settings.py`
- Test: `tests/test_embedder_vllm.py`

**Step 1: Write failing tests**

```python
# tests/test_embedder_vllm.py
"""Tests for vLLM-based embedder."""
from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from kycai.rag.embedder import embed_text


async def test_embed_text_returns_vector():
    """Mock the HTTP call and verify we get a 1536-dim vector."""
    mock_response = AsyncMock()
    mock_response.status_code = 200
    mock_response.json = lambda: {
        "data": [{"embedding": [0.1] * 1536}]
    }

    mock_client = AsyncMock()
    mock_client.post = AsyncMock(return_value=mock_response)
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=False)

    with patch("kycai.rag.embedder.httpx.AsyncClient", return_value=mock_client):
        vec = await embed_text("hello world")

    assert len(vec) == 1536
    assert vec[0] == pytest.approx(0.1)


async def test_embed_text_fallback_on_error():
    """If vLLM is unavailable, fall back to hash-based stub."""
    with patch("kycai.rag.embedder._VLLM_AVAILABLE", False):
        vec = await embed_text("test")

    assert len(vec) == 1536
    # Hash-based: deterministic
    vec2 = await embed_text("test")
    assert vec == vec2
```

**Step 2: Run tests to verify they fail**

Run: `pytest tests/test_embedder_vllm.py -v`
Expected: FAIL (attribute errors or import errors)

**Step 3: Rewrite embedder with vLLM + fallback**

```python
# src/kycai/rag/embedder.py
"""Text embedder — vLLM /v1/embeddings with hash-based fallback.

Uses vLLM's OpenAI-compatible embeddings endpoint when available.
Falls back to deterministic SHA-256-based vectors when vLLM is down.
"""
from __future__ import annotations

import hashlib
import struct

import httpx

from kycai.config import get_settings

_VLLM_AVAILABLE: bool = True  # toggled by tests or health checks


async def embed_text(text: str) -> list[float]:
    """Return a 1536-dim embedding vector for *text*."""
    if _VLLM_AVAILABLE:
        try:
            return await _embed_vllm(text)
        except Exception:
            pass
    return _embed_hash(text)


async def _embed_vllm(text: str) -> list[float]:
    """Call vLLM /v1/embeddings endpoint."""
    settings = get_settings()
    url = f"{settings.vllm_base_url}/embeddings"

    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(
            url,
            json={"input": text, "model": settings.embedding_model},
            headers={"Authorization": f"Bearer {settings.vllm_api_key}"},
        )
        resp.raise_for_status()
        data = resp.json()
        return data["data"][0]["embedding"]


def _embed_hash(text: str) -> list[float]:
    """Deterministic SHA-256-based 1536-dim vector (offline fallback)."""
    digest = hashlib.sha256(text.encode()).digest()
    blocks: list[bytes] = []
    counter = 0
    while len(b"".join(blocks)) < 1536 * 4:
        h = hashlib.sha256(digest + counter.to_bytes(4, "big")).digest()
        blocks.append(h)
        counter += 1

    raw = b"".join(blocks)[: 1536 * 4]
    raw_floats = list(struct.unpack(f">{1536}f", raw))
    cleaned = [f if f == f and abs(f) < 1e30 else 0.0 for f in raw_floats]
    max_abs = max((abs(v) for v in cleaned), default=1.0) or 1.0
    return [v / max_abs for v in cleaned]
```

**Step 4: Add `embedding_model` to settings**

In `src/kycai/config/settings.py`, add after `rag_score_threshold`:

```python
embedding_model: str = "BAAI/bge-m3"
```

**Step 5: Run tests**

Run: `pytest tests/test_embedder_vllm.py tests/test_rag_isolation.py -v`
Expected: ALL PASS (new + existing RAG tests)

**Step 6: Commit**

```bash
git add src/kycai/rag/embedder.py src/kycai/config/settings.py tests/test_embedder_vllm.py
git commit -m "feat: replace stub embedder with vLLM-based embedder + hash fallback"
```

---

## Task 9: Wire RAG into Orchestrator

**Files:**
- Modify: `src/kycai/agents/orchestrator.py`
- Test: `tests/test_orchestrator_rag.py`

**Step 1: Write failing test**

```python
# tests/test_orchestrator_rag.py
"""Tests for RAG retrieval in orchestrator."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from kycai.agents.orchestrator import Orchestrator


def _mock_client(reply: str = "answer") -> MagicMock:
    client = MagicMock()
    client.chat = AsyncMock(return_value=reply)
    return client


def _mock_rag_store(results: list[dict]) -> MagicMock:
    store = MagicMock()
    store.search = AsyncMock(return_value=results)
    return store


async def test_rag_context_injected():
    client = _mock_client()
    rag = _mock_rag_store([
        {"content": "Python was created by Guido", "source": "wiki", "metadata": {}},
    ])

    orch = Orchestrator(client=client, rag_store=rag)
    await orch.handle_text(111, None, "who created python", plan="pro")

    messages = client.chat.call_args[0][0]
    system = messages[0]["content"]
    assert "Python was created by Guido" in system


async def test_rag_skipped_for_free_plan():
    client = _mock_client()
    rag = _mock_rag_store([{"content": "data", "source": "x", "metadata": {}}])

    orch = Orchestrator(client=client, rag_store=rag)
    await orch.handle_text(111, None, "question", plan="free")

    # RAG should not be called for free plan
    rag.search.assert_not_called()


async def test_rag_not_available():
    """No rag_store means no RAG injection."""
    client = _mock_client()
    orch = Orchestrator(client=client)

    resp = await orch.handle_text(111, None, "hello")
    assert resp.text == "answer"
```

**Step 2: Run tests to verify they fail**

Run: `pytest tests/test_orchestrator_rag.py -v`
Expected: FAIL — `TypeError: Orchestrator.__init__() got an unexpected keyword argument 'rag_store'`

**Step 3: Add rag_store to Orchestrator**

Add `rag_store` parameter to `__init__()`:

```python
def __init__(
    self,
    client: LLMClient | None = None,
    skill_registry: SkillRegistry | None = None,
    rag_store: RagStore | None = None,
) -> None:
    self._client = client or LLMClient()
    self._skills = skill_registry
    self._rag = rag_store
```

In `handle_text()`, after skill injection and before building messages:

```python
from kycai.config.plans import get_plan

# RAG retrieval (pro plan only)
if self._rag is not None and user_id is not None:
    cfg = get_plan(plan)
    if cfg.get("rag", False):
        try:
            results = await self._rag.search(session=None, user_id=user_id, query=text)
            if results:
                rag_context = "\n".join(f"- {r['content']}" for r in results)
                system = f"{system}\n\n[Relevant context]\n{rag_context}"
        except Exception:
            pass  # RAG failure is non-critical
```

**Step 4: Run all orchestrator tests**

Run: `pytest tests/test_orchestrator_rag.py tests/test_orchestrator_skills.py tests/test_orchestrator_history.py tests/test_orchestrator_prompt.py -v`
Expected: ALL PASS

**Step 5: Commit**

```bash
git add src/kycai/agents/orchestrator.py tests/test_orchestrator_rag.py
git commit -m "feat: wire RAG retrieval into orchestrator for pro users"
```

---

## Task 10: Final Integration Test + Push

**Files:**
- No new files

**Step 1: Run full test suite with coverage**

Run: `pytest --cov=kycai --cov-report=term-missing -q`
Expected: All tests PASS, coverage > 51% (should increase with new modules)

**Step 2: Run linter**

Run: `ruff check src tests && ruff format --check src tests`
Expected: All clean

**Step 3: Fix any issues found**

If any tests fail or linter errors, fix them before proceeding.

**Step 4: Commit any fixes**

```bash
git add -A
git commit -m "fix: resolve integration issues"
```

**Step 5: Push all commits**

```bash
git push origin master
```

**Step 6: Verify CI passes**

Check GitHub Actions at: https://github.com/demidovsemen98-dev/kycai/actions
Expected: CI workflow passes (lint + test)
