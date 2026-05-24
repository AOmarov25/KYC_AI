# 02 — Architecture

> **Last updated:** 2026-04-23 · **Applies to:** `c3d0042`+

## 30,000-foot view

```mermaid
flowchart LR
  subgraph Ext[Internet / External]
    User((User))
    TG[Telegram]
    CFEdge[Cloudflare edge<br/>api.kycai.net]
  end

  subgraph OpHost[Operator-managed host]
    CF[cloudflared<br/>tunnel efdcead6-…]
  end

  subgraph ZT[ZeroTier VLAN 10.42.53.0/24]
    CF -.-> Alex1
  end

  subgraph Alex1[Alex1 — NVIDIA Blackwell]
    subgraph DockerStack[Docker Compose stack]
      Tra[traefik]
      APIv1[kyc-api-v1-1<br/>FastAPI]
      Bot[kyc-telegram-bot-1<br/>aiogram polling]
      LLM[litellm-proxy<br/>+ vllm-reasoning<br/>+ vllm-coder]
      PG[(postgres)]
      RD[(redis)]
      KA[kafka]
      VA[vault]
      OBS[prometheus<br/>grafana<br/>alertmanager]
    end
  end

  subgraph Alex2[Alex2 — AMD ROCm]
    LC[llama.cpp chat<br/>Q4_K_M GGUF]
  end

  User -->|HTTPS| CFEdge --> CF --> Alex1
  User -->|DM| TG --> Bot
  Bot --> PG
  Bot --> RD
  Bot --> LLM
  APIv1 --> PG
  APIv1 --> RD
  APIv1 --> LLM
  LLM -.remote.-> LC
  Tra -.label-routes.-> APIv1
  OBS --> PG
  OBS --> APIv1
  OBS --> Bot
```

Detailed Mermaid source: [diagrams/system-topology.md](diagrams/system-topology.md).

## Service inventory (24 containers)

Grouped by role. Get the live list with
`docker ps --format "table {{.Names}}\t{{.Status}}"`.

### App / API (4)

| Service | Purpose |
|---|---|
| `kyc-api-v1-1` | FastAPI serving `/api/v1/*` (notes, folders, revisions, wikilinks, api-keys, me, billing, zeroclaw). |
| `kyc-telegram-bot-1` | aiogram 3.x polling-mode bot; 20+ command handlers. |
| `kyc-traefik-1` | Reverse proxy, docker-label + file-provider routing; v2.11 (Phase 11.6 bump). |
| `kyc-backup-cron-1` | Hourly Postgres + daily vault backups. |

### Data (4)

| Service | Purpose |
|---|---|
| `kyc-postgres-1` | Postgres 16, DB `kycai`, user `kycai`. Single DB for everything — no separate LiteLLM DB (we tried, reverted). |
| `kyc-redis-1` | Redis 7 for rate-limit counters, plan cache, conflict-resolution payload stash, Celery broker ref (not used yet). |
| `kyc-valkey` | Valkey (Redis fork) instance. |
| `kyc-vault-1` | HashiCorp Vault for secret storage (LiteLLM virtual keys, referral tokens). |

### LLM / AI (4)

| Service | Purpose |
|---|---|
| `kyc-litellm-proxy-1` | LiteLLM gateway at `:4000`. Routes by `kus-chat` / `kus-reasoning` / `kus-coder` model names with a 5-signal complexity router. |
| `kyc-vllm-reasoning` | vLLM serving `Huihui-Qwen3.6-35B-A3B-abliterated-NVFP4` on Alex1 Blackwell. |
| `kyc-vllm-coder-new` | vLLM serving `Qwen3-Coder-30B-A3B-Instruct-FP8`. |
| `kyc-readerlm` | Jina ReaderLM for URL-to-markdown on web fetches. |

**On Alex2** (separate host via private link `10.200.0.1 ↔ 10.200.0.2`
and also accessible via `ssh alex2`): llama.cpp ROCm chat model
`Youssofal/Qwen3.6-35B-A3B-Abliterated-Heretic-GGUF` Q4_K_M. LiteLLM
reaches it via `REMOTE_CHAT_API_BASE` env.

### Ingest / misc (3)

| Service | Purpose |
|---|---|
| `kyc-searxng` | Meta-search endpoint for web_search tool. |
| `kyc-eval-cron` | Phase 6A periodic eval runner. |
| `kyc-kafka-1` | Kafka broker (event infrastructure; limited use today). |

### Observability (8)

| Service | Purpose |
|---|---|
| `kyc-prometheus-1` | Scrapes everything; 13 jobs, 14+ alert rule groups. |
| `kyc-grafana-1` | 10+ dashboards (phase-* naming convention). Admin password rotation pending. |
| `kyc-alertmanager-1` | Routes alerts to Telegram notification channel. |
| `kyc-cadvisor-1` | Container metrics (caveat: tracks systemd cgroups not docker container names; see gotchas). |
| `kyc-blackbox-exporter-1` | HTTP probes against internal service health endpoints. |
| `kyc-node-exporter-1` | Host metrics. |
| `kyc-postgres-exporter-1` | Postgres metrics. |
| `kyc-metrics-exporter` | Custom app-specific Prometheus pushes. |
| `kyc-pushgateway` | Batch-job metric push target (eval runs). |

## External integrations

### Cloudflare Tunnel

Serves `api.kycai.net` to the public internet. Runs on an
**operator-managed host** (NOT Alex1 — Alex1 has a separate, unrelated
cloudflared daemon for `api.matrixx.website`, still running but
pointed at a dead target). Details:
[docs/dr/runbooks/tunnel-infrastructure.md](../dr/runbooks/tunnel-infrastructure.md).

### ZeroTier VLAN 10.42.53.0/24

Private mesh network connecting Alex1, the operator-managed cloudflared
host, and Alex2. Alex1's IP on the network is `10.42.53.183`; api-v1
is docker-proxy-bound at `10.42.53.183:8001` so only ZT peers reach it.

### Mihomo proxy (on Alex1)

Runs as a systemd service; hijacks outbound DNS with a "fake-IP"
sinkhole returning `198.18.0.x` for every public hostname. This is
**why Alex1 cannot honestly probe** its own `api.kycai.net` — the
lookup gets sinkholed. Workarounds in
[docs/dr/runbooks/external-diagnostics.md](../dr/runbooks/external-diagnostics.md).

### Telegram

Bot uses aiogram 3.x polling mode (not webhook). Token in `.env`;
webhook-mode envs (`TELEGRAM_WEBHOOK_URL`, etc.) are pre-provisioned
but dormant. Proxy via Mihomo if `TELEGRAM_PROXY_URL` is set.

## Network topology (where a request goes)

**Public API** (`curl https://api.kycai.net/api/v1/health`):

```
Internet user
  → Cloudflare edge (TLS termination, proxied A record)
  → CF Tunnel (UUID efdcead6-…, QUIC outbound-only)
  → operator-managed cloudflared host
  → ZeroTier network 10.42.53.0/24
  → Alex1 10.42.53.183:8001 (docker-proxy)
  → kyc-api-v1-1:8000 (FastAPI)
  → handler / service / Postgres | Redis | LiteLLM
```

**Telegram bot** (user DMs the bot):

```
User Telegram client
  → Telegram infrastructure (api.telegram.org)
  → kyc-telegram-bot-1 long-polling loop (outbound-only)
  → aiogram dispatcher → Router → handler
  → service layer → Postgres | Redis | LiteLLM | Vault
  → bot.send_message (back to user via Telegram)
```

**LLM call inside a handler**:

```
handler
  → LiteLLM SDK client
  → litellm-proxy:4000/v1/...  (HTTP, inside kus-internal Docker net)
  → complexity router → tier-gated model selection
  → routed to vllm-reasoning / vllm-coder (Alex1) or Alex2 llama.cpp
  → response → handler → user
```

## Data flow — one invoice cycle (Phase 12)

```mermaid
sequenceDiagram
  participant U as User (Telegram)
  participant B as Bot
  participant DB as Postgres
  participant P as Payment provider
  participant A as api-v1 (webhook)

  U->>B: /subscribe
  B->>U: 3-tier inline keyboard
  U->>B: click Pro
  B->>U: USDT TRC20 / ERC20 keyboard
  U->>B: click USDT TRC20
  B->>DB: INSERT billing_invoices (status=pending)
  B->>U: wallet address + invoice id
  U->>P: send $30 USDT to wallet
  P->>A: POST /api/billing/webhooks/usdt (HMAC-signed)
  A->>A: verify HMAC, timestamp, wallet, confirmations
  A->>DB: invoice.status=paid
  A->>DB: INSERT subscription_events (plan_upgraded)
  A->>DB: users.plan=pro
  A->>B: (via bot app.state) notify_plan_upgraded
  B->>U: "Оплата получена! Free → Pro"
```

Full code path: [kycai/telegram/commerce_commands.py](../../src/kycai/telegram/commerce_commands.py)
→ [kycai/billing/service.py](../../src/kycai/billing/service.py)
→ [kycai/billing/tier_upgrade.py](../../src/kycai/billing/tier_upgrade.py).

## Background jobs (APScheduler)

**7 jobs** stored in `apscheduler_jobs` table. Inspect:

```bash
docker exec kyc-postgres-1 psql -U kycai -d kycai \
  -c "SELECT id, next_run_time FROM apscheduler_jobs ORDER BY next_run_time;"
```

| Job | Purpose |
|---|---|
| `backup_postgres_hourly` | Full pg_dump to `/opt/kyc/logs/backups/postgres/hourly/` + offsite Alex2 mirror |
| `backup_vault_daily` | Vault notes snapshot |
| `rag_reindex_repair` | Re-embed any notes with stale/missing chunks |
| `retention_cleanup` | Delete soft-deleted notes past their plan's retention window |
| `orphan_detection` | Detect orphan rows (user deleted, notes remained) |
| `backup_verify_monthly` | Restore-test the most recent snapshot |
| `dr_drill_monthly` | Full DR-drill scenario walk-through |

The **7-job invariant** is enforced by ops: a migration or feature
that accidentally unregisters a job triggers an incident. Growth
(7 → 8) is fine when justified.

## See also

- [04-repository-layout.md](04-repository-layout.md) — where each service's code lives
- [06-request-flow.md](06-request-flow.md) — deeper sequence diagrams
- [09-operations.md](09-operations.md) — how to deploy and observe this stack
- [diagrams/](diagrams/) — rendered Mermaid sources
