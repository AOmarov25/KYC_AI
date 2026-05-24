# 06 — Request Flow

> **Last updated:** 2026-04-23 · **Applies to:** `c3d0042`+

How a user request traverses the system. Two main paths: HTTP API and
Telegram bot.

## HTTP API request

```mermaid
sequenceDiagram
  participant C as Client (curl, SDK, browser)
  participant CFE as Cloudflare edge
  participant CFT as CF Tunnel (efdcead6-…)
  participant OP as Operator host cloudflared
  participant ZT as ZeroTier 10.42.53.0/24
  participant DP as docker-proxy<br/>10.42.53.183:8001
  participant API as kyc-api-v1-1:8000<br/>FastAPI
  participant MW as Middlewares<br/>(auth, rate-limit, obs)
  participant H as Route handler
  participant S as Service layer
  participant PG as Postgres
  participant RD as Redis
  participant LLM as LiteLLM proxy

  C->>CFE: GET /api/v1/notes<br/>Authorization: Bearer ck_live_…
  CFE->>CFT: QUIC over Cloudflare backbone
  CFT->>OP: tunnel protocol
  OP->>ZT: HTTP over ZT
  ZT->>DP: TCP :8001
  DP->>API: TCP :8000
  API->>MW: middleware chain
  MW->>MW: authorize() → verify ck_live_ → AuthContext
  MW->>RD: rate_limit_check (rpm / rpd / tpd / burst)
  MW->>H: dispatch to route
  H->>S: NotesService.list(user_id, ...)
  S->>PG: SELECT FROM user_notes WHERE user_id=? AND deleted_at IS NULL
  PG-->>S: rows
  S-->>H: DTOs
  H-->>API: Pydantic response
  API-->>MW: observability bump
  API-->>DP: HTTP response
  DP-->>ZT: ...
  ZT-->>OP: ...
  OP-->>CFT: ...
  CFT-->>CFE: ...
  CFE-->>C: 200 JSON
```

Mermaid source: [diagrams/request-flow-api.md](diagrams/request-flow-api.md).

### Key steps and where they live

| Step | Where |
|---|---|
| TLS termination | Cloudflare edge |
| Tunnel routing | Operator-managed cloudflared (NOT Alex1) |
| ZeroTier routing | ZT VLAN peers (operator host + Alex1) |
| HTTP entry | [src/kycai/main.py](../../src/kycai/main.py) `create_app()` |
| Middleware — auth | [src/kycai/api/auth.py](../../src/kycai/api/auth.py) `require_api_auth` / `authorize` |
| Middleware — rate limit | [src/kycai/api/v1/](../../src/kycai/api/v1/) deps — calls `rate_limit.limiter` |
| Handler | [src/kycai/api/v1/notes.py](../../src/kycai/api/v1/notes.py), `me.py`, `folders.py`, `revisions.py`, `billing.py` |
| Service | [src/kycai/vault/repository.py](../../src/kycai/vault/repository.py), `billing/service.py`, … |
| DB | asyncpg via SQLAlchemy 2.x; `AsyncSession` from `db.session.get_session` |
| Cache / counters | Redis via `kycai.rate_limit.limiter` helpers |
| LLM | `kycai.llm.lite_client` → LiteLLM proxy at `litellm-proxy:4000` |

### Auth in two flavours

- **JWT** (`API_AUTH_MODE=jwt`) — bot mints signed JWTs for its
  WebSocket-like bridge; scope `ops:*` lives here.
- **API key** (`ck_live_…`) — public integrators mint via
  `/api/v1/api-keys` (JWT-authed) or bot `/api_key new`; scope
  `vault:read` / `vault:write` / `vault:admin`.

The `authorize(...)` wrapper in `api/auth.py` detects format via
prefix (`ck_live_`) and dispatches. Phase 11 hardening: API keys
cannot mint JWT-scoped (`ops:*`) operations.

## Telegram bot request

```mermaid
sequenceDiagram
  participant U as User
  participant TG as Telegram api.telegram.org
  participant B as kyc-telegram-bot-1<br/>aiogram polling loop
  participant MW as AccessMiddleware +<br/>RateLimitMiddleware +<br/>ObservabilityMiddleware
  participant R as Router (command / callback)
  participant H as Handler coroutine
  participant S as Service layer
  participant PG as Postgres
  participant RD as Redis
  participant LLM as LiteLLM

  B->>TG: long poll (getUpdates)
  TG-->>B: Update{message: "/plan"}
  B->>MW: dispatcher enters middleware chain
  MW->>MW: AccessMiddleware → user allowed?
  MW->>RD: RateLimitMiddleware → bump + check
  MW->>R: dispatch by filter
  R->>H: cmd_plan(message, session_factory, redis)
  H->>PG: get_or_create_user / get_user_plan
  H->>RD: get_usage → rpm/rpd/tpd counters
  H->>LLM: (optional) for /ask /code /think flows
  H->>TG: bot.send_message → formatted reply
  TG-->>U: message
```

Mermaid source: [diagrams/request-flow-bot.md](diagrams/request-flow-bot.md).

### Key details

- **Polling, not webhook.** `dp.start_polling(...)` in
  [src/kycai/telegram/bot.py:164](../../src/kycai/telegram/bot.py). `TELEGRAM_MODE=polling`.
  Webhook envs exist but are dormant.
- **DI via dispatcher data.** `dp["session_factory"] = session_factory`
  and `dp["redis"] = redis` are set in `create_dispatcher`; handlers
  declare them as parameter kwargs and aiogram injects.
- **Middlewares** run before the handler:
  - `AccessMiddleware` — checks `user_access` table for
    admin-gated surfaces.
  - `RateLimitMiddleware` — bumps + checks chat RPM/RPD/TPD.
  - `ObservabilityMiddleware` — Prometheus counters + latency histograms.
- **Session scoping.** Each handler opens its own session:
  `async with session_factory() as s:`. One transaction per handler call.

## Where rate limiting applies

| Path | Counters | Enforcement point |
|---|---|---|
| Chat (Telegram) | `rate:rpm:{tid}`, `rate:rpd:{tid}`, `rate:tpd:{tid}` | `RateLimitMiddleware` on message dispatch |
| Vault writes (Telegram /note) | `vault:ops:{tid}:{YYYY-MM-DD}` | `_rate_limit_check_and_bump` in note handler |
| Public API `/api/v1/*` | `rate:vault_api:rpm/rpd/tpd/burst:{subject}` | FastAPI dependency on protected routes |

The two paths have **separate counters**. A user can burn their chat
quota and still have `vault_api` budget (and vice versa). This is
intentional — power users driving the API shouldn't collide with
their casual /ask usage.

## Where auth applies

| Path | Auth mechanism |
|---|---|
| Telegram bot commands | Implicit via `message.from_user.id` (trusted — Telegram's identity) |
| `/api/v1/*` — JWT path | Bot mints JWT, passes via `Authorization: Bearer eyJ…`; verified in `auth.py` |
| `/api/v1/*` — API key path | `Authorization: Bearer ck_live_…`; hash lookup against `user_api_keys.key_hash` |
| `/api/billing/invoices` | Requires `billing:write` scope |
| `/api/billing/webhooks/usdt` | HMAC-SHA256 signature + timestamp window (300s max skew) + wallet address match |

Telegram bot trusts the update payload — aiogram already verified the
Telegram-side signature. There is no double-auth step inside the bot.

## See also

- [07-business-logic.md](07-business-logic.md) — tier-gated behaviour the handlers enforce
- [11-security-model.md](11-security-model.md) — deeper auth + HMAC details
- [diagrams/request-flow-api.md](diagrams/request-flow-api.md) and [diagrams/request-flow-bot.md](diagrams/request-flow-bot.md) — standalone Mermaid sources
