# KycAI Refactor: Ready-Made Stack

**Date:** 2026-02-23
**Status:** Approved
**Goal:** Replace custom LLM/orchestrator/RAG code with production-grade libraries.

## New Dependencies

```
pip install pydantic-ai litellm mem0ai semantic-router
```

| Library | Version | Purpose | Stars |
|---------|---------|---------|-------|
| pydantic-ai | 1.62+ | Agent orchestration, tool calling, history | 15k |
| litellm | 1.x | LLM routing, all providers via 1 API | 47k |
| mem0ai | 1.x | Memory layer (vector + graph), RAG replacement | 35k |
| semantic-router | 0.1.12 | Intent routing (chat vs coder) | 3.2k |

## vLLM Models

| Role | Model | litellm name |
|------|-------|-------------|
| Chat/orchestrator | dphn/Dolphin-Mistral-24B-Venice-Edition | `hosted_vllm/dphn/Dolphin-Mistral-24B-Venice-Edition` |
| Coding agent | bknyaz/Qwen3-Coder-Next-REAM | `hosted_vllm/bknyaz/Qwen3-Coder-Next-REAM` |
| Embeddings | BAAI/bge-m3 | `hosted_vllm/BAAI/bge-m3` |

## Refactoring Map

### DELETE (replaced by libraries)

| File | Lines | Replaced by |
|------|-------|-------------|
| `src/kycai/llm/client.py` | 46 | litellm `completion()` / `acompletion()` |
| `src/kycai/llm/router.py` | 20 | semantic-router `RouteLayer` |
| `src/kycai/agents/orchestrator.py` | 119 | pydantic-ai `Agent` |
| `src/kycai/rag/embedder.py` | 40 | litellm `embedding()` |
| `src/kycai/rag/store.py` | 108 | mem0 `Memory` |

### CREATE (new wrappers)

| File | Purpose |
|------|---------|
| `src/kycai/llm/provider.py` | litellm config: model list, api_base, routing |
| `src/kycai/agents/bot_agent.py` | pydantic-ai Agent definition with tools |
| `src/kycai/agents/router.py` | semantic-router setup (chat vs coder routes) |
| `src/kycai/memory/store.py` | mem0 Memory wrapper with per-user isolation |
| `src/kycai/skills/__init__.py` | Skills loader (custom, ~80 lines) |
| `src/kycai/skills/loader.py` | SkillMeta, SkillRegistry, match/load |

### KEEP (unchanged)

| File | Reason |
|------|--------|
| `src/kycai/telegram/*` | aiogram handlers — pydantic-ai has no Telegram adapter |
| `src/kycai/access/*` | Business logic, unique to KycAI |
| `src/kycai/rate_limit/limiter.py` | RPD/TPD — too specific for generic libraries |
| `src/kycai/config/*` | Settings, plans — infrastructure |
| `src/kycai/db/*` | Models, session, redis — unchanged |
| `src/kycai/workspace/*` | Security-critical path traversal protection |
| `src/kycai/profile/*` | Onboarding, user context |
| `src/kycai/observability/*` | Logging, metrics |
| `src/kycai/tools/*` | search, voice, sandbox — wired as pydantic-ai tools |

### MODIFY (adapt to new stack)

| File | Change |
|------|--------|
| `src/kycai/main.py` | Init litellm config, create pydantic-ai Agent, init mem0, load skills |
| `src/kycai/telegram/handlers.py` | Call pydantic-ai Agent instead of Orchestrator |
| `src/kycai/telegram/session_commands.py` | Clear pydantic-ai history + mem0 user memory |
| `src/kycai/config/settings.py` | Add mem0 config, litellm config, semantic-router config |
| `src/kycai/config/plans.py` | Update free: rpd=5, add rag flag |
| `pyproject.toml` | Add new dependencies |
| `tests/conftest.py` | Mock litellm instead of LLMClient |

## Architecture

```
User (Telegram) → aiogram → AccessGate → RateLimiter(RPD/TPD)
                                              ↓
                                    semantic-router.match(text)
                                              ↓
                                    ┌─────────┴──────────┐
                                    │ "chat"             │ "coder"
                                    ↓                    ↓
                            pydantic-ai Agent    pydantic-ai Agent
                            model=Dolphin-24B    model=Qwen3-Coder
                                    │
                    ┌───────────────┼───────────────┐
                    ↓               ↓               ↓
              skills.match()   mem0.search()   tools.*
              (inject to       (RAG context)   (search, sandbox)
               system prompt)
                    │
                    ↓
              litellm.acompletion()
              (via vLLM http://localhost:8000/v1)
                    │
                    ↓
              Save to history (pydantic-ai → Redis)
              Save to mem0 (auto-extraction)
                    │
                    ↓
              stream_reply() / message.answer()
```

## Implementation Order

1. **Install deps** — `pip install pydantic-ai litellm mem0ai semantic-router`
2. **litellm provider** — `llm/provider.py` with model config
3. **semantic-router** — `agents/router.py` intent routing
4. **pydantic-ai Agent** — `agents/bot_agent.py` with tools
5. **mem0 memory** — `memory/store.py` per-user isolation
6. **Skills loader** — `skills/loader.py` (custom, simple)
7. **Wire handlers** — update telegram handlers to use new agent
8. **Update plans** — RPD limits, plan from DB
9. **Delete old code** — remove `llm/client.py`, `llm/router.py`, `agents/orchestrator.py`, `rag/`
10. **Tests** — update all tests for new stack
11. **Verify CI** — push, check GitHub Actions

## Out of Scope

- Billing (Stars + Crypto) — Phase 2
- Sub-agents (Celery workers) — Phase 2
- Voice (faster-whisper) — Phase 2
- 8B worker / 70B premium models — Phase 2
- Prompt injection filter — Phase 2
- Grafana dashboards — Phase 2
