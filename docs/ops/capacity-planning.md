# Capacity Planning — KycAI Platform

**Date**: 2026-04-24
**Scope**: Alex1 + Alex2 bare-metal, 19 kyc-* containers, Telegram polling bot, LiteLLM proxy

---

## 1. Hardware Snapshot (live)

| Node | CPU | RAM | GPU | VRAM total | Disk |
|------|-----|-----|-----|-----------|------|
| Alex1 | AMD EPYC 9334 (32c) | 436 GiB | RTX PRO 6000 Blackwell | 95.6 GiB | 11 TB `/data` (2% used, 205 GiB) |
| Alex2 | Intel i9-14900KS | 61 GiB | AMD RX 7900 XTX | 24 GiB | — |

Live measurements (2026-04-24): Alex1 RAM used 45 GiB / 436 GiB; GPU VRAM used 86.5 GiB / 95.6 GiB.

VRAM allocation by process (nvidia-smi --query-compute-apps):

```
42090 MiB  vllm-reasoning (kus-reasoning, NVFP4, --gpu-memory-utilization 0.30)
31568 MiB  vllm-coder-new  (kus-coder,    FP8,   --gpu-memory-utilization 0.42)
 8920 MiB  vllm-router     (routing model,       --gpu-memory-utilization 0.08)
 3952 MiB  readerlm        (llama.cpp ReaderLM-v2)
```

Total allocated: ~86.5 GiB, ~10.7 GiB free.
Source: `docker-compose.models.v2.yml` lines 91, 164, 260; live nvidia-smi.

Alex2 VRAM: llama.cpp chat (`kus-chat`, Q4_K_M, `-ngl 35`) uses ~20 GiB of 24 GiB usable.
Source: `CLAUDE.md` hardware table; `-ngl 35` cap was set because `-ngl 999` caused OOM.

---

## 2. Steady-State Capacity Table

Sources: `src/kycai/config/plans.py` (PLANS dict, TIER_CLOUD_MATRIX); `src/kycai/config/settings.py` lines 193-198.

```
+------------+---------+--------+----------+-------------------+-----------------+------------------+
| Plan       | Telegram| Tele-  | Telegram | Cloud-$           | Vault API        | Concurrent users |
|            | RPM     | RPD    | TPD/day  | daily / monthly   | RPM / RPD        | (estimated)      |
+------------+---------+--------+----------+-------------------+-----------------+------------------+
| free       |  10     |   5    |  50 000  | $0.00 / $0.00     |  60 / 1 000      | ~2–3             |
| pro        |  60     | unlim  | 500 000  | $0.20 / $2.00     | 600 / 20 000     | ~15–20           |
| zeroclaw   | unlim   | unlim  | unlim    | $1.00 / $15.00    | 6 000/ 200 000   | ~50 (infra limit)|
| enterprise | unlim   | unlim  | unlim    | $5.00 / $100.00   | unlim / unlim    | ~50 (infra limit)|
+------------+---------+--------+----------+-------------------+-----------------+------------------+
```

**Concurrent user estimates (math)**:
- Average LLM call duration: ~15 s (reasoning, estimated from TTFT histogram showing P50 TTFT ~40 ms + ~200 tok * 1/168 tok/s for reasoning, ~300 tok * 1/150 tok/s for coder).
- Free users: 5 RPD = 5 requests/day; at 10 RPM cap, two simultaneous free users can saturate the RPM bucket in 1 minute. Practical concurrent headroom before queuing: 2-3.
- Pro users: 60 RPM / 4 requests typical session = 15 slots before rate-limit collision.
- zeroclaw/enterprise: limited by the hardware ceiling (see Section 4), not plan caps.
- Cloud-$ caps: `TIER_CLOUD_MATRIX` in `plans.py` lines 127-146. `OPENROUTER_API_KEY` not present in `.env` as of 2026-04-24; cloud promotion is latent (Stage 5 note: `logs/stage5-activation.md`).

---

## 3. Per-Request Resource Cost

TTFT histogram data from live vLLM `/metrics` endpoints (2026-04-24, 4042 reasoning samples, 1205 coder samples).

```
+---------------------------+----------------+------------+----------+----------+------------------+
| Request type              | VRAM-seconds   | Postgres   | Redis    | Cloud $  | P50 / P95 TTFT   |
|                           | (estimated)    | ops        | ops      | (if used)| (TTFT only)      |
+---------------------------+----------------+------------+----------+----------+------------------+
| Simple chat (kus-chat)    | ~20 s * 20 GB  | 2 (R+W)    | 3 (RPM)  | $0       | Alex2 network    |
|                           |  = 400 GB·s    |            |          |          | not instrumented |
| Reasoning (kus-reasoning) | ~30 s * 42 GB  | 2          | 3        | $0 local | ~40 ms / ~250 ms |
|                           |  = 1 260 GB·s  |            |          |          |                  |
| Coder (kus-coder)         | ~25 s * 32 GB  | 2          | 3        | $0 local | ~20 ms / ~40 ms  |
|                           |  = 800 GB·s    |            |          |          |                  |
| Cloud reasoning (or-r1)   | ~0             | 2 + budget | 3        | ~$0.002  | unmeasured       |
|                           |                | row read   |          | per call |                  |
| web_search + synthesize   | ~30 s * 42 GB  | 2          | 3        | $0       | + Tavily/SearXNG |
|                           |  = 1 260 GB·s  |            |          |          | RTT ~500–2000 ms |
| vault_search (RAG)        | ~5 s * 32 GB   | 4 (chunk   | 3        | $0       | pgvector HNSW    |
|                           |  = 160 GB·s    | query+log) |          |          | ~41 ms P95       |
+---------------------------+----------------+------------+----------+----------+------------------+
```

Notes:
- VRAM-seconds are estimated: model VRAM * generation duration; actual KV cache usage is measured 0.0% at idle on both vLLM servers.
- Postgres pool: `pool_size=5, max_overflow=10` → 15 max connections (`src/kycai/db/session.py` lines 45-46).
- Redis ops per call: 3 (rpm incr, rpd incr, tpd incr); `limiter.py` key schema `rate:rpm:{tid}`, `rate:rpd:{tid}`, `rate:tpd:{tid}`.
- Vault P95 search latency 41 ms from Phase 8B closure (HNSW + BM25 + RRF).
- Tavily free tier: 1 000 API calls/month (external limit, not enforced in code; no counter in `metrics.py`).
- Cloud cost estimate: DeepSeek-R1 via OpenRouter $0.55/$2.19 per Mtok in/out; a 1000-token call ≈ $0.002.

---

## 4. Bottleneck Order Under Growth

As DAU grows from today (~5–10 admin/dev users) toward external onboarding:

```
Priority  Resource               Why it saturates first
--------  ---------------------  --------------------------------------------------
1 (first) llama.cpp chat slots   Alex2 kus-chat has --parallel 2 (32 768-token ctx).
                                  Two simultaneous chat requests fully occupy it.
                                  Source: alex2 docker-compose.alex2.yml line 84-85.

2         aiogram event loop      Single-process polling bot. All handlers share one
                                  asyncio event loop; one blocking DB call blocks all
                                  others. No multi-worker support in polling mode.
                                  Source: CLAUDE.md "polling mode, single-process".

3         vLLM KV cache /         --max-num-seqs 64 on both reasoning and coder,
          VRAM headroom           --max-num-batched-tokens 8192. Only 10.7 GiB VRAM
                                  free. A third model or longer contexts would OOM.
                                  Source: docker-compose.models.v2.yml lines 92-95,
                                  176-179.

4         Postgres pool           pool_size=5 + max_overflow=10 = 15 connections hard
                                  ceiling (session.py:45-46). At 15 concurrent users
                                  each holding an async session, the pool blocks.

5         Tavily API quota        1 000 calls/month free tier. 10 DAU making 3 web
                                  searches/day = 900 calls/month. Saturates at ~12 DAU
                                  doing regular web search.

6         Redis rate-limit        Redis at 2% CPU, 6 MiB RAM, very low pressure.
                                  Saturation point is above 10 000 RPM.

7         Cloud $ cap             OPENROUTER_API_KEY not configured; cloud promotion
                                  is latent (stage5-activation.md). When live: free
                                  tier $0/day hard-blocked; pro $0.20/day ~100 cloud
                                  calls; enterprise $5.00/day ~2 500 calls.
```

---

## 5. Scaling Levers

### Vertical

| Service | Lever | Estimated gain | Cost / complexity |
|---------|-------|----------------|-------------------|
| kus-chat (Alex2 llama.cpp) | Increase `--parallel` from 2 to 4 | 2x concurrent chat slots; requires `-c 32768 * 4 = 131072` ctx allocated | Free (CPU RAM headroom: 41 GiB free on Alex2); risk of VRAM OOM at full ngl unless ngl reduced |
| kus-reasoning VRAM | Raise `--gpu-memory-utilization` from 0.30 to 0.35 | ~5 GiB more KV cache → longer contexts without eviction | Reduces coder headroom; total would be 0.77 vs current 0.72 |
| Postgres pool | Raise `pool_size` from 5 to 20 in `db/session.py:45` | Supports 30 concurrent DB sessions | Zero hardware cost; asyncpg pool is cheap; change one line |
| vLLM --max-num-seqs | Raise from 64 to 128 on coder | Higher batch utilisation under concurrent load | No VRAM cost (sequence limit is scheduling, not KV allocation); test for memory pressure first |

### Horizontal

| Lever | Benefit | Current blocker |
|-------|---------|-----------------|
| Webhook mode + multiple bot workers | Telegram webhook replaces long-polling; N uvicorn workers behind Traefik | Polling mode hard-coded in bot entrypoint; requires `setWebhook` call + reverse-proxy routing (Traefik already present). One-day effort. |
| Move kus-coder to Alex2 | Frees ~31.5 GiB VRAM on Alex1 for a 70B model | Alex2 VRAM is full (20 GiB used by chat). Must upgrade Alex2 GPU or reduce chat ngl to create headroom. |
| Add remote 70B (OpenRouter or self-hosted) | Offload complex reasoning without Alex1 VRAM | `OPENROUTER_API_KEY` not set; `or-sonnet-4` alias defined in `litellm-config.yaml:188` but unreachable; Stage 5 cloud gate is latent until sqlalchemy+asyncpg added to LiteLLM image. |
| Second Postgres replica | Read scaling, DR | Not needed below 1 000 DAU given current query volume; add read replica via pg streaming when pool exhaustion observed |
| Kafka consumer scale-out | Async event fan-out for analytics | Already present (kyc-kafka-1). No consumers beyond internal audit log. |

---

## 6. Growth Runway Table

Assumes average user mix: 60% chat, 30% reasoning, 10% coder; 5 requests/user/day; no caching benefit from prefix caching at short queries.

```
+----------+-----------------------------------------------------------------------+
| DAU      | Required changes (in order)                                           |
+----------+-----------------------------------------------------------------------+
| 100      | 1. Increase --parallel on Alex2 kus-chat from 2 → 4 (free, low risk)  |
|          | 2. Raise Postgres pool_size to 20 (session.py:45, one line)            |
|          | 3. Upgrade Tavily to paid ($35/mo for 10k calls/mo)                    |
|          | 4. Configure OPENROUTER_API_KEY to activate cloud overflow              |
|          | 5. Switch Telegram bot to webhook mode for horizontal scaling           |
+----------+-----------------------------------------------------------------------+
| 1 000    | All of the above, plus:                                                 |
|          | 6. Webhook mode + 4 uvicorn workers behind Traefik (aiogram loop fix)  |
|          | 7. Add Postgres read replica; adjust session factory for read path      |
|          | 8. Add Alex2 GPU (RX 7900 XTX → higher VRAM card) OR offload coder     |
|          |    to a third node to free Alex1 VRAM for a second reasoning instance  |
|          | 9. Redis Cluster or Valkey replication (currently single-node)         |
|          | 10. Add sqlalchemy+asyncpg to LiteLLM image to unlock cloud budget gate|
+----------+-----------------------------------------------------------------------+
| 10 000   | All of the above, plus:                                                 |
|          | 11. Kubernetes migration (Helm charts exist in docs/architecture/;      |
|          |     K8s-readiness partially documented)                                 |
|          | 12. Separate LLM inference cluster (vLLM multi-node or cloud fallback) |
|          | 13. CDN / edge caching for static RAG responses                        |
|          | 14. Rate-limit Redis → Redis Cluster (sharded) or Dragonfly             |
|          | 15. Kafka consumers for async LLM pre-warming + result caching          |
|          | 16. pgvector HNSW index tuning (ef_construction, m) for note_chunks    |
+----------+-----------------------------------------------------------------------+
| 100 000  | Full re-architecture: stateless inference microservices, multi-region  |
|          | Postgres with Citus or CockroachDB, object storage for vault blobs,    |
|          | dedicated embedding GPU cluster, separate billing service.             |
|          | Not achievable on current two-node bare metal.                         |
+----------+-----------------------------------------------------------------------+
```

---

## 7. Observability Gaps

Current instrumentation (`src/kycai/observability/metrics.py`, `prometheus/prometheus.yml`, `grafana/dashboards/`):

**Instrumented today:**
- `kycai_requests_total`, `kycai_latency_ms` (LLM requests, by model_role)
- `kycai_telegram_latency_ms`, `kycai_telegram_polling_lag_ms`
- `kycai_api_latency_ms`, `kycai_api_requests_total` (REST API)
- `kycai_redis_ping_ms`, `kycai_postgres_ping_ms`
- `kycai_cloud_call_cost_usd`, `kycai_cloud_call_latency_ms`, `kycai_cloud_budget_blocked_total`
- `kycai_search_provider_wins_total`, `kycai_crawl4ai_latency_seconds`, `kycai_readerlm_latency_seconds`
- `kycai_subagent_runs_total`, `kycai_agent_iterations`
- `vllm:num_requests_running`, `vllm:kv_cache_usage_perc`, `vllm:time_to_first_token_seconds` (scraped from vLLM)
- node-exporter, cadvisor, postgres-exporter on all containers
- SLO alerts: API p99 < 500 ms, 5xx < 1% (`prometheus/rules/slo-alerts.yml`)

**Missing — critical for 10x load:**

```
Gap                                   Impact at 10x              Where to add
------------------------------------  -------------------------  ---------------------------------
No vLLM queue depth alert             Silent backpressure; users  Prometheus rule on
(vllm:num_requests_waiting > N)       time out with no warning    vllm:num_requests_waiting
No concurrent active request gauge    Cannot detect event-loop    Add Gauge in middleware.py
per Telegram handler                  saturation                   observe_telegram_handler()
No Alex2 llama.cpp /metrics scrape    Chat tier invisible to      Set --metrics flag on
(--metrics flag not set per obs. 3792) Prometheus/Grafana         llama-server in alex2 compose
No per-plan / per-user token usage    Cannot enforce TPD at       Add Counter{plan,user_id} in
dashboard                             scale; only Redis counters   metrics-exporter
No Tavily call counter                Quota exhaustion silent;     Add kycai_tavily_calls_total
(no metric in metrics.py)             falls to DDG with no alert   in tools/search.py
No cloud budget utilisation gauge     Over-spend risk when        Publish daily_spend/cap ratio
(static cap, not runtime tracking)    OPENROUTER_API_KEY is live   via metrics-exporter
No Kafka consumer lag metric          Cannot detect audit-log     kafka-exporter sidecar or
                                      backpressure                 JMX exporter
No p95/p99 LLM generation latency     Cannot distinguish TTFT     Observe vllm:e2e_request_
dashboard panel (only TTFT panels)    from decode slowness         latency_seconds in Grafana
No DB pool saturation alert           Silent connection waits at  Alert on pg pool wait time
(pool_size=5 ceiling)                 15+ concurrent users         via postgres-exporter
```

Source: `src/kycai/observability/metrics.py` (full metric list); `prometheus/prometheus.yml` scrape targets; obs. 3792 (llama.cpp metrics gap).

---

## 8. Risks Before External User Onboarding

```
Risk                               Severity   Detail
---------------------------------  ---------  -----------------------------------------------
Single-process polling bot         Critical   One blocking handler stalls all other users.
                                              Must switch to webhook + multiple workers before
                                              any public announcement.

kus-chat --parallel 2              Critical   Two concurrent chat users fully saturate Alex2.
                                              Third user queues; Alex2 has no vLLM-style
                                              request queue visibility.

OPENROUTER_API_KEY absent          High       Cloud overflow (Stage 5) is fully latent. If
                                              local VRAM saturates under load, there is no
                                              automatic cloud escape hatch. The LiteLLM
                                              pre-call budget gate also fails because
                                              sqlalchemy+asyncpg are absent from the LiteLLM
                                              image (logs/stage5-activation.md).

Tavily free tier (1 000 calls/mo)  High       12 DAU doing web search exhausts the quota.
                                              No counter, no alert, no fallback metric.
                                              Brave key is empty (BRAVE_SEARCH_API_KEY= in
                                              .env line 186); fallback chain is SearXNG →
                                              (Brave skipped) → DDG → Tavily.

Postgres pool_size=5               High       15 connections max. A slow pgvector query
                                              during a vault_search spike can stall the
                                              entire connection pool and block Telegram
                                              handlers waiting on DB session acquire.

No content filter on abliterated   High       kus-reasoning and kus-chat are abliterated
models                                        models with no safety filter (CLAUDE.md Hard
                                              NOs). User-facing surface must have disclaimer
                                              or filter before public onboarding.

Alex2 single GPU, no failover      Medium     If Alex2 goes offline, kus-chat is unavailable;
                                              LiteLLM has no fallback alias defined for chat
                                              tier to Alex1.

Redis single-node (no replication) Medium     Rate-limit counters and session data live in
                                              one Redis instance (kyc-redis-1). No replica,
                                              no persistence configured beyond default AOF.
```

---

## Summary

**Current capacity**: approximately 2-3 simultaneous free-tier users or 5-8 simultaneous pro users before either llama.cpp chat slots (Alex2, hard limit 2) or the aiogram event loop becomes the binding constraint.

**Primary bottleneck today**: Alex2 `kus-chat --parallel 2`. Any growth scenario requiring more than two concurrent chat users needs this addressed first.

**Top 3 actionable recommendations:**

1. **Increase Alex2 llama.cpp to `--parallel 4`** (`docker-compose.alex2.yml` line 84): free capacity gain, requires validating VRAM headroom at the reduced ngl. Enables 4x chat concurrency at zero cost.

2. **Switch Telegram bot to webhook mode with 2+ uvicorn workers**: removes the single-process event-loop bottleneck that will stall all users under modest load. Traefik is already present and configured. Estimated: one day of work.

3. **Raise Postgres `pool_size` from 5 to 20** (`src/kycai/db/session.py:45`) and set up a Tavily paid plan ($35/mo) + populate `BRAVE_SEARCH_API_KEY`: both are zero-infrastructure changes that unblock the next growth tier and prevent silent quota failures before any external users are onboarded.
