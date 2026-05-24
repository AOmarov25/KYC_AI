# 03 — Stack and Dependencies

> **Last updated:** 2026-04-23 · **Applies to:** `c3d0042`+

Why each technology was picked, and what alternative was considered.

## Runtime

| Tech | Why | Alternatives considered |
|---|---|---|
| Python 3.14 | Latest + async maturity; pyproject.toml pins `>=3.12`. `uv` used for fast dependency resolution. | 3.13 would work identically. Go / Rust rejected — team fluency + aiogram/FastAPI richness win. |
| FastAPI | Async-native, Pydantic V2 built-in, OpenAPI auto-gen. | Starlette alone — too bare. Django REST — too heavy. aiohttp — less ecosystem. |
| aiogram 3.x | Most actively maintained async Telegram lib. Router composition is clean. | python-telegram-bot — less async-native. raw aiohttp — reinventing. |
| SQLAlchemy 2.x (async) | Mature ORM; 2.x async path is first-class. | SQLModel — thin wrapper, rejected for runtime overhead. tortoise — smaller ecosystem. |
| asyncpg | Fast async Postgres driver; SQLAlchemy 2.x wraps it. | psycopg 3 async — also works; asyncpg has edge on throughput. |
| pydantic-settings | Typed env config. | Plain `os.environ` dict — rejected for loose typing. dotenv-only — no validation. |

## Data

| Tech | Why | Notes |
|---|---|---|
| Postgres 16 | One DB for everything (users, notes, billing, revisions, embeddings via pgvector). | Tried separate LiteLLM DB — reverted, added complexity without benefit. See CLAUDE.md. |
| pgvector | Native HNSW + cosine similarity for RAG embeddings (Phase 8B). | pinecone / qdrant — external SaaS rejected; pgvector keeps the stack in one box. |
| Redis 7 | Rate-limit counters, plan cache (`plan:{tid}`), conflict stash, Celery broker (future). | Valkey fork also runs alongside (`kyc-valkey`) for a dedicated purpose. |
| Vault (HashiCorp) | Secret storage for LiteLLM virtual keys per user (Phase 6/7). | Plain env vars — rejected for per-user key rotation. AWS Secrets — external cost + no. |
| Kafka | Event infrastructure (limited use today). | Redis streams — chose Kafka for future horizontal scale. |

## LLM

| Tech | Why | Notes |
|---|---|---|
| LiteLLM | Unified API gateway, per-virtual-key budgeting, router hooks. | OpenRouter — paid middleware. Raw backend calls — lose per-user key accounting. |
| vLLM (CUDA) | Fast inference on Alex1 Blackwell (RTX PRO 6000). cu130-nightly for Blackwell support. | TGI — slower. llama.cpp — used on Alex2 instead. |
| llama.cpp (ROCm) | Alex2 RDNA3 (RX 7900 XTX). ROCm builds. | vLLM ROCm — less mature, tried and reverted. |
| Qwen3.6 / Qwen3-Coder | Abliterated reasoning + chat; official FP8 coder. See CLAUDE.md for model cards + disclaimer note. | Model selection driven by quality/VRAM tradeoffs documented in `docs/architecture/`. |

Active models (see [CLAUDE.md](../../CLAUDE.md) for canonical list):

| Role | Model | VRAM | Host |
|---|---|---|---|
| Reasoning | `sakamakismile/Huihui-Qwen3.6-35B-A3B-abliterated-NVFP4` | 29 GB | Alex1 (vLLM) |
| Coder | `Qwen/Qwen3-Coder-30B-A3B-Instruct-FP8` | 32 GB | Alex1 (vLLM) |
| Chat | `Youssofal/Qwen3.6-35B-A3B-Abliterated-Heretic-GGUF` Q4_K_M | 20 GB | Alex2 (llama.cpp) |

## HTTP infrastructure

| Tech | Why | Notes |
|---|---|---|
| Traefik v2.11 | Docker-label routing; v2.11 bump in Phase 11.6 for Docker Engine 29.1.3 compat. | nginx — more boilerplate; traefik's docker provider is cleaner for compose stacks. |
| Cloudflare Tunnel | Public internet → origin without opening inbound ports. Outbound-only QUIC. | ngrok — free tier throttled. VPN + exposed nginx — wider attack surface. |
| ZeroTier | Private mesh connecting Alex1 + Alex2 + tunnel host. | Tailscale — equally valid; ZeroTier was already in place. WireGuard raw — more setup. |

## Observability

| Tech | Why |
|---|---|
| Prometheus | Standard; `kyc-prometheus-1` scrapes 13 jobs, evaluates 14+ rule groups. |
| Grafana | 10+ dashboards provisioned via file-provider under `grafana/dashboards/`. |
| Alertmanager | Routes alerts to Telegram channel via bot token. |
| structlog | JSON-friendly structured logs across the Python codebase. |
| OpenTelemetry (partial) | Some spans; broader rollout is roadmap. |

## Tooling (dev/test/deploy)

| Tool | Why |
|---|---|
| `uv` | Fast Python package manager; `Makefile` uses `uv run --python 3.14 --with-editable '.[dev]' ...` for test-all. |
| `alembic` | Schema migrations. Numbered monotonically (`0001_init_schema` … `0013_subscription_events`). |
| `pytest` | Test runner. `pytest-asyncio` for async tests. |
| `docker compose` | Orchestration. One compose file at repo root (`docker-compose.yml`), model overlay at `docker-compose.models.v2.yml`. |
| `Makefile` | Canonical test/eval entrypoints (`make test-all`, `make test-live`, `make eval`). |
| Conventional Commits | `feat(scope):`, `fix(scope):`, `refactor(scope):`, `docs(scope):`, `test(scope):`, `ops(scope):`, `security(scope):`. |

## Secrets & config

- `.env` (gitignored) is the canonical runtime config source. Shadow copies forbidden.
- `.env.example` is the schema (committed).
- `pydantic-settings` loads + validates.
- No secrets in code or commits. HMAC webhook secrets, LiteLLM master key, HF token, API JWT secret — all in `.env`.
- Vault (HashiCorp) for per-user LiteLLM virtual keys.

## What the stack is NOT using

Explicitly excluded, for reference:

- Celery — redis broker is there but not actually scheduling async tasks yet. APScheduler does the cron work.
- Alembic autogenerate — migrations are hand-written to avoid surprise column drops. `scripts/alembic_sanity.sh` gates.
- nginx — Traefik covers the reverse-proxy role.
- Any ORM other than SQLAlchemy 2.x.
- Any test runner other than pytest.
- Any JS-side application — there is no web UI yet (Phase 13+ landing page is planned).
