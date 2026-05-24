# KycAI MVP Product Design

**Date:** 2026-02-23
**Status:** Approved
**Phase:** MVP (Phase 1 of 3)

## Vision

Commercial self-hosted Telegram bot built on local LLMs (vLLM) for 2000-5000 MAU.
Inspired by OpenClaw's architecture: hierarchical AI entities (Tools → Skills → Agents → Sub-agents),
per-user workspace isolation, freemium model.

**Hardware target:** RTX PRO 6000 96GB, EPYC 9334 32c/64t, 512GB ECC RAM.

## What Already Works (12 PRs merged)

- FastAPI backend with health endpoints
- vLLM integration (2 models: Dolphin-Mistral-24B chat, Qwen3-Coder coder)
- Intent routing (chat vs coder via regex)
- Access control (pairing, allowlist, gate, middleware)
- User workspace isolation (filesystem, path traversal protection)
- Rate limiter (RPM/TPD via Redis)
- RAG infrastructure (pgvector schema, RagStore with tenant isolation)
- Telegram bot (onboarding FSM, admin commands, streaming)
- Prometheus metrics endpoint (counters defined, not yet instrumented)
- 157 tests, 51% coverage

## MVP Scope — 4 Modules

### Module 1: Conversation History (Redis-backed)

**Problem:** Orchestrator is completely stateless. Each message is a fresh single-turn call.

**Design:**
- Redis key: `chat:{tid}:history` — JSON list of `[{role, content, timestamp}]`
- Max messages: configurable via `Settings.history_max_messages` (default 20)
- TTL: 24h for free plan, 7d for pro plan
- On each request: load history → prepend to LLM messages → append user+assistant after response
- `/new` and `/reset` commands already exist — wire them to clear the history key
- Streaming: append final assembled response after stream completes

**Files to modify:**
- `agents/orchestrator.py` — load/save history around LLM calls
- `telegram/handlers.py` — pass Redis to orchestrator
- `telegram/session_commands.py` — wire `/new` to delete history key
- `config/settings.py` — add `history_max_messages`, `history_ttl_free`, `history_ttl_pro`

**Files to create:**
- `chat/history.py` — `load_history()`, `append_message()`, `clear_history()`, `trim_history()`

### Module 2: Skills Loader (Filesystem → Prompt Injection)

**Problem:** Empty `skills/` dir, no loading mechanism. Skills are core to the product — they give the bot domain knowledge.

**Design:**
- Skills are markdown files in `skills/` directory with YAML frontmatter:
  ```yaml
  ---
  name: trading-analysis
  description: Analyze crypto/stock charts and market data
  keywords: [trading, crypto, chart, market, stock, price, technical analysis]
  tier: free  # or "pro"
  ---
  # Trading Analysis
  ## Use When
  User asks about market analysis, chart patterns, price predictions...
  ```
- On app startup: scan `skills/`, parse frontmatter, build in-memory index `{name → SkillMeta(keywords, tier, filepath)}`
- On each request: keyword match user message against skill keywords → load matching skill content → inject into system prompt before user message
- Max skills per request: 2 (to avoid context bloat)
- Skills directory is read-only volume in Docker (already configured)

**Files to create:**
- `skills/loader.py` — `SkillMeta`, `SkillRegistry`, `load_skills()`, `match_skills(message)`
- `skills/__init__.py`
- Example skills: `skills/general_assistant.md`, `skills/coding_best_practices.md`

**Files to modify:**
- `agents/orchestrator.py` — inject matched skill content into system prompt
- `main.py` — load skill registry on startup

### Module 3: Plan Resolution from DB

**Problem:** `plan = "free"` is hardcoded everywhere. Rate limits and features don't reflect actual user plan.

**Design:**
- Add `get_user_plan(session, telegram_id) -> str` — queries `users` table, returns plan name
- Cache in Redis for 5 min: `plan:{tid}` → plan name (avoid DB hit every request)
- Update `plans.py` to match vision:
  - Free: 5 RPD (requests per day), basic models only, no RAG
  - Pro: unlimited RPD, all models, RAG access, 70B model access
- Replace all hardcoded `"free"` in handlers, session_commands

**Files to modify:**
- `config/plans.py` — update PLANS dict to match actual quotas
- `rate_limit/limiter.py` — add `check_daily_limit()` (RPD) alongside RPM
- `telegram/handlers.py` — fetch real plan, pass to rate limiter
- `telegram/session_commands.py` — fetch real plan for `/status`, `/usage`

**Files to create:**
- `db/queries.py` — `get_user_plan()`, `set_user_plan()`

### Module 4: Real Embedder (vLLM-based)

**Problem:** SHA-256 stub produces meaningless vectors. RAG is built but useless.

**Design:**
- Use vLLM's `/v1/embeddings` endpoint (already running)
- Embedding model: `BAAI/bge-m3` (multilingual, great for Russian, ~1.5GB VRAM)
- Replace stub `Embedder.embed()` with async HTTP call to vLLM
- Wire RAG retrieval into orchestrator: before LLM call, search relevant embeddings
- Add document ingestion: `/upload` command or auto-ingest from user workspace files

**Files to modify:**
- `rag/embedder.py` — replace SHA-256 stub with vLLM HTTP client
- `agents/orchestrator.py` — add RAG retrieval step before LLM call
- `config/settings.py` — add `embedding_model`, `rag_top_k`

**Files to create:**
- `telegram/document_handler.py` — handle file uploads → extract text → embed → upsert to RagStore

## Out of Scope (Phase 2+)

### Phase 2: Monetization & Workers
- Billing (Telegram Stars + Crypto Pay API)
- Sub-agents via Celery (parallel 8B model workers)
- 8B worker model + 70B premium model routing
- Voice (faster-whisper STT + Edge-TTS)
- Metrics instrumentation (increment counters in handlers)

### Phase 3: Security & Operations
- Prompt injection pre-filter (lightweight classifier)
- Docker network segmentation (internal + external networks)
- Grafana dashboards
- Automated backups
- Load testing (Locust)

## Architecture After MVP

```
User (Telegram)
    │
    ▼
[Telegram Bot (aiogram)]
    │
    ├── AccessGate (pairing/allowlist)
    ├── Rate Limiter (RPD from plan in DB)
    │
    ▼
[Orchestrator]
    ├── Load conversation history (Redis)
    ├── Match skills (filesystem keywords)
    ├── RAG retrieval (pgvector + vLLM embeddings)
    ├── Build system prompt (base + skills + RAG + profile + history)
    ├── Route intent (chat vs coder)
    └── Call LLM (vLLM) → stream response → save to history
```

## Success Criteria

- Bot remembers conversation context across messages
- Skills are automatically injected based on user question
- Free users limited to 5 requests/day, pro users unlimited
- RAG search returns semantically relevant results
- All existing 157 tests still pass + new tests for each module
