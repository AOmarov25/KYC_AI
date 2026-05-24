# LLM + Tools + Observability Implementation Plan (PR#7-#12)

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Wire vLLM into Telegram handlers with rate-limiting, streaming, per-user RAG, gated tools, and Prometheus metrics.

**Architecture:** LLMClient wraps openai.AsyncOpenAI pointing at vLLM; a regex router picks chat/coder model; an Orchestrator builds prompts and calls the client. Rate limits sit in Redis (RPM+TPD). Streaming edits a single Telegram message in-place, splitting on overflow. RAG uses pgvector with mandatory `WHERE user_id` filters. Tools are gated by plan. Metrics are no-op when prometheus_client is absent.

**Tech Stack:** openai≥1.40 (AsyncOpenAI), aiogram 3.x, Redis (FakeRedis in tests), SQLAlchemy async + pgvector, pytest-asyncio auto mode, ruff.

---

## PR#7 — LLM client + router + orchestrator

| File | Action |
|------|--------|
| `src/kycai/llm/__init__.py` | update exports |
| `src/kycai/llm/client.py` | create |
| `src/kycai/llm/router.py` | create |
| `src/kycai/agents/__init__.py` | update exports |
| `src/kycai/agents/orchestrator.py` | create |
| `tests/test_llm_router.py` | create |
| `tests/test_orchestrator_prompt.py` | create |

## PR#8 — Rate limiting + plans + session commands

| File | Action |
|------|--------|
| `src/kycai/config/plans.py` | create (Python constants, no yaml dep) |
| `src/kycai/rate_limit/__init__.py` | update |
| `src/kycai/rate_limit/limiter.py` | create |
| `src/kycai/telegram/session_commands.py` | create |
| `tests/fake_redis.py` | update (add incrby) |
| `tests/test_rate_limiter.py` | create |
| `tests/test_status_usage_format.py` | create |

## PR#9 — Streaming + wired handlers

| File | Action |
|------|--------|
| `src/kycai/config/settings.py` | update (stream_mode field) |
| `src/kycai/telegram/streaming.py` | create |
| `src/kycai/telegram/handlers.py` | rewrite |
| `src/kycai/telegram/bot.py` | update (all routers in order) |
| `tests/test_streaming_chunking.py` | create |
| `tests/test_typing_best_effort.py` | create |

## PR#10 — RAG store (pgvector, user-isolated)

| File | Action |
|------|--------|
| `src/kycai/rag/__init__.py` | update |
| `src/kycai/rag/embedder.py` | create (stub) |
| `src/kycai/rag/store.py` | create |
| `tests/test_rag_isolation.py` | create |

## PR#11 — Tools MVP (gated by plan)

| File | Action |
|------|--------|
| `src/kycai/tools/__init__.py` | update |
| `src/kycai/tools/search.py` | create |
| `src/kycai/tools/voice.py` | create |
| `src/kycai/tools/sandbox.py` | create |
| `tests/test_tools_gating.py` | create |

## PR#12 — Observability (metrics + degraded vLLM)

| File | Action |
|------|--------|
| `src/kycai/observability/metrics.py` | create |
| `src/kycai/main.py` | update |
| `tests/test_ready_checks_vllm.py` | create |
| `tests/test_metrics_endpoint.py` | create |

---

## Run commands

```bash
# in repo root
pytest -q
ruff check src tests
```
