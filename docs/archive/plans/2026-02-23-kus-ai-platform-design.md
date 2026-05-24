---
name: kus-ai-platform
description: KuS AI Platform — Telegram AI Platform with chatbot and personal ZeroClaw modes
status: approved
created: 2026-02-23T06:04:51Z
updated: 2026-02-23T06:04:51Z
---

# KuS AI Platform — Design Document

**Goal:** Unified Telegram AI platform with two modes — shared AI chatbot (3 local LLM models via LiteLLM Router) and personal ZeroClaw instance (user's own bot, shared LLM backend).

**Architecture:** Monolithic FastAPI service managing both chatbot mode and ZeroClaw container orchestration. LiteLLM Proxy as shared LLM gateway for all consumers.

**Tech Stack:** FastAPI, aiogram, LiteLLM, Docker SDK, PostgreSQL, Redis, vLLM, ZeroClaw

---

## 1. Overview

KuS AI Platform provides two user-facing modes:

- **KuS AI (Chatbot)** — Users message a shared Telegram bot (`@KuSAIBot`). An AI router automatically selects the optimal model (8B/24B/70B) based on query complexity. Rate-limited by tier (free/pro).

- **ZeroClaw KuS AI (Personal)** — Users bring their own BotFather token. The platform deploys an isolated ZeroClaw container with the user's bot connected to the shared LLM backend. Full AI agent capabilities (tools, memory, workspace).

### Why ZeroClaw over OpenClaw

OpenClaw has critical security issues (CVE-2026-25253 RCE, 341 malicious skills in ClawHub, 42k exposed instances). ZeroClaw is a security-first Rust alternative:
- ~5MB RAM idle (vs ~200-400MB OpenClaw)
- No skill marketplace (no supply chain attacks)
- Localhost-only gateway by default
- Non-root container execution (UID 65534)
- Native vLLM/LiteLLM support via `custom:` provider

---

## 2. Architecture

```
                        Telegram Users
                             |
              +--------------+--------------+
              v                              v
     @KuSAIBot (main)              @UserBot1, @UserBot2...
     (aiogram, long-polling)        (ZeroClaw containers)
              |                              |
              v                              |
+-----------------------------+              |
|  KuS AI Platform (FastAPI)  |              |
|                             |              |
|  +--- Chat Module --------+ |              |
|  | LiteLLM Router          | |              |
|  | Rate Limiter            | |              |
|  | History (Redis)         | |              |
|  | Skills Loader           | |              |
|  +-------------------------+ |              |
|                             |              |
|  +--- ZeroClaw Module ----+ |              |
|  | Container Orchestrator  |<--------------+
|  | User Registry          | |    (manages)
|  | Health Monitor         | |
|  +-------------------------+ |
|                             |
|  +--- Web Panel ----------+ |
|  | Dashboard              | |
|  | Settings               | |
|  +-------------------------+ |
+-----------------------------+
              |
   +----------+-----------+
   v                       v
LiteLLM Proxy (4000)   PostgreSQL + Redis
   |
   +-------+-------+
   v       v       v
vLLM 8B  vLLM 24B vLLM 70B
(8001)   (8002)   (8003)
```

### Key Decisions

- LiteLLM Proxy runs as a separate docker-compose service (port 4000). Used by both platform and ZeroClaw containers.
- ZeroClaw containers connect to LiteLLM Proxy via Docker internal network (`kus-internal`).
- Single PostgreSQL for platform metadata (users, instances, subscriptions).
- Redis for cache, sessions, rate limiting, chat history.
- Docker socket mounted into platform container for Docker SDK access.

---

## 3. Chat Module (Shared Chatbot)

User messages `@KuSAIBot`. The platform:

1. **Rate limit** — checks RPM/RPD/TPD by plan (free/pro)
2. **LiteLLM Router** selects model by complexity:
   - Simple queries (greetings, translation) -> **8B** `dphn/Dolphin3.0-Llama3.1-8B`
   - Medium tasks (analysis, explanation) -> **24B** `dphn/Dolphin-Mistral-24B-Venice-Edition`
   - Complex (reasoning, code, math) -> **70B** `unsloth/Qwen3-Coder-Next-GGUF`
3. **History** — Redis, up to 20 messages (free) / 50 (pro)
4. **Skills** — injected into system prompt by keyword matching

### Pricing Tiers

| Feature | Free | Pro |
|---|---|---|
| RPD | 5 | unlimited |
| RPM | 10 | 60 |
| TPD | 50K | 500K |
| Models | 8B only | 8B/24B/70B |
| RAG | no | yes |
| History | 20 msg | 50 msg |

### LiteLLM Router Config

```yaml
model_list:
  - model_name: kus-ai-8b
    litellm_params:
      model: hosted_vllm/dphn/Dolphin3.0-Llama3.1-8B
      api_base: http://vllm-8b:8001/v1
      api_key: internal-key
  - model_name: kus-ai-24b
    litellm_params:
      model: hosted_vllm/dphn/Dolphin-Mistral-24B-Venice-Edition
      api_base: http://vllm-24b:8002/v1
      api_key: internal-key
  - model_name: kus-ai-70b
    litellm_params:
      model: hosted_vllm/unsloth/Qwen3-Coder-Next-GGUF
      api_base: http://vllm-70b:8003/v1
      api_key: internal-key

router_settings:
  routing_strategy: cost-based-routing
```

---

## 4. ZeroClaw Module (Personal Mode)

### User Flow

1. User sends `/zeroclaw` to `@KuSAIBot`
2. Bot shows inline buttons with description and price
3. User confirms -> bot asks for BotFather token
4. User sends token (format `123456:ABC-DEF...`)
5. Platform:
   - Validates token via Telegram `getMe` API
   - Encrypts and stores in DB
   - Launches ZeroClaw Docker container
   - Configures: user's token + LiteLLM Proxy address
6. Bot replies: "Your bot @username_bot is running!"

### Container Template

```yaml
zeroclaw-user-{tid}:
  image: ghcr.io/zeroclaw-labs/zeroclaw:latest
  environment:
    API_KEY: "${per_user_litellm_key}"
    PROVIDER: "custom:http://litellm-proxy:4000/v1"
    ZEROCLAW_MODEL: "kus-ai-24b"
    TELEGRAM_BOT_TOKEN: "${user_telegram_token}"
  volumes:
    - zeroclaw-data-{tid}:/zeroclaw-data
  user: "65534"
  restart: unless-stopped
  deploy:
    resources:
      limits:
        memory: 256M
        cpus: "0.25"
  networks:
    - kus-internal
```

### Lifecycle Management

- **Create**: `docker.containers.run()` via Docker SDK for Python
- **Suspend**: `container.stop()` after 30 min inactivity
- **Resume**: `container.start()` on user command
- **Health**: `zeroclaw doctor` inside container, periodic checks
- **Delete**: `container.remove()` + volume cleanup

### Resource Budget (1 server: 96GB VRAM, 512GB RAM)

- ZeroClaw idle: ~5MB RAM per container
- 50 containers = ~250MB RAM total
- vLLM models (8B+24B+70B) ≈ ~80-96GB VRAM

### Security

- Tokens encrypted at rest (Fernet/AES) in PostgreSQL
- Each container in isolated Docker network
- Per-user API key in LiteLLM for rate limiting
- No host filesystem access
- Non-root execution (UID 65534)
- `allowed_users` in ZeroClaw config limits bot to owner only

---

## 5. Data Model

### New Tables

```sql
-- Extend users table
ALTER TABLE users ADD COLUMN plan TEXT DEFAULT 'free';  -- free/pro/zeroclaw

-- ZeroClaw instances
CREATE TABLE zeroclaw_instances (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID REFERENCES users(id) ON DELETE CASCADE,
    telegram_token_enc BYTEA NOT NULL,
    bot_username TEXT,
    container_id TEXT,
    status TEXT DEFAULT 'creating',  -- creating/running/stopped/error
    created_at TIMESTAMPTZ DEFAULT now(),
    last_active_at TIMESTAMPTZ DEFAULT now()
);

-- Subscriptions
CREATE TABLE subscriptions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID REFERENCES users(id) ON DELETE CASCADE,
    plan TEXT NOT NULL,              -- free/pro/zeroclaw
    started_at TIMESTAMPTZ DEFAULT now(),
    expires_at TIMESTAMPTZ,
    active BOOLEAN DEFAULT true
);
```

### REST API

| Method | Path | Description |
|--------|------|-------------|
| POST | `/api/zeroclaw/create` | Create ZeroClaw instance |
| DELETE | `/api/zeroclaw/{id}` | Delete instance |
| POST | `/api/zeroclaw/{id}/start` | Start container |
| POST | `/api/zeroclaw/{id}/stop` | Stop container |
| GET | `/api/zeroclaw/{id}/status` | Container status |
| GET | `/api/zeroclaw/my` | My instances |
| GET | `/api/admin/instances` | All instances (admin) |

### Telegram Commands (main bot)

- `/start` — welcome, mode selection
- `/chat` — switch to chatbot mode
- `/zeroclaw` — request personal ZeroClaw
- `/status` — current plan and usage
- `/stop` — stop my ZeroClaw
- `/help` — help

---

## 6. Infrastructure (docker-compose)

```yaml
services:
  kus-platform:
    build: .
    environment:
      DATABASE_URL: postgresql+asyncpg://kus:kus@postgres:5432/kus
      REDIS_URL: redis://redis:6379/0
      TELEGRAM_BOT_TOKEN: ${MAIN_BOT_TOKEN}
      DOCKER_HOST: unix:///var/run/docker.sock
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock
    depends_on: [postgres, redis, litellm-proxy]
    networks: [kus-internal]

  litellm-proxy:
    image: ghcr.io/berriai/litellm:main-latest
    volumes:
      - ./litellm-config.yaml:/app/config.yaml
    command: ["--config", "/app/config.yaml", "--port", "4000"]
    networks: [kus-internal]

  vllm-8b:
    image: vllm/vllm-openai:latest
    command: >
      --model dphn/Dolphin3.0-Llama3.1-8B
      --enable-auto-tool-choice --tool-call-parser hermes
      --port 8001 --api-key internal-key
    deploy:
      resources:
        reservations:
          devices: [{driver: nvidia, count: 1, capabilities: [gpu]}]
    networks: [kus-internal]

  vllm-24b:
    image: vllm/vllm-openai:latest
    command: >
      --model dphn/Dolphin-Mistral-24B-Venice-Edition
      --enable-auto-tool-choice --tool-call-parser hermes
      --port 8002 --api-key internal-key
    networks: [kus-internal]

  vllm-70b:
    image: vllm/vllm-openai:latest
    command: >
      --model unsloth/Qwen3-Coder-Next-GGUF
      --enable-auto-tool-choice --tool-call-parser hermes
      --port 8003 --api-key internal-key
    networks: [kus-internal]

  postgres:
    image: pgvector/pgvector:pg16
    environment:
      POSTGRES_USER: kus
      POSTGRES_PASSWORD: kus
      POSTGRES_DB: kus
    volumes:
      - pg-data:/var/lib/postgresql/data
    networks: [kus-internal]

  redis:
    image: redis:7-alpine
    volumes:
      - redis-data:/data
    networks: [kus-internal]

networks:
  kus-internal:
    driver: bridge

volumes:
  pg-data:
  redis-data:
```

### VRAM Budget

- 8B model: ~16GB VRAM
- 24B model: ~48GB VRAM
- 70B GGUF (Q4): ~32GB VRAM
- Total: ~96GB (fits RTX PRO 6000 96GB)

---

## 7. Testing Strategy

- Unit tests: each module independently (FakeRedis, mock Docker SDK)
- Integration tests: container lifecycle (create/start/stop/remove)
- E2E: Telegram bot flow with test bot token
- Security: token encryption roundtrip, container isolation verification
