# Phase 7A — Self-hosted fetch cascade

**Landed**: 2026-04-21 on branch `phase-7-work` (commits 4808183 → f27b118)
**Replaces**: Jina Reader as the primary HTML-to-Markdown backend.
**Owner acceptance**: ReaderLM-v2 usage approved (user confirmed
2026-04-21 03:35 UTC); `mradermacher/ReaderLM-v2-GGUF` Q5_K_M picked
per user's HuggingFace search hint.

## Motivation

Before Phase 7A, `kycai.tools.search.web_fetch()` called
`r.jina.ai/<url>` as the first tier with Trafilatura as fallback.
Trade-offs that triggered the move:

- Jina Reader is rate-limited per API key and geo-blocks anonymous IPs
  with HTTP 451 (documented in Phase 5.5 post-mortem).
- `JINA_API_KEY` is a recurring monthly cost; self-hosted replaces it
  with fixed infrastructure load.
- No LLM-cleaning stage meant messy JS-rendered pages leaked raw HTML
  into agent contexts.

## Architecture

```
    web_fetch(url)
        │
        ├── SSRF gate (is_safe_url)
        │
        ▼
   ┌──────────────────┐         ok  ┌───────────────────┐
   │ Tier 1:          │─────────────│ Markdown returned │
   │ Trafilatura      │             └───────────────────┘
   │ (static HTML)    │   empty/err
   └──────────────────┘─────┐
                             ▼
   ┌──────────────────┐         ok  ┌───────────────────┐
   │ Tier 2:          │─────────────│ Markdown returned │
   │ Crawl4AI         │             └───────────────────┘
   │ (Alex2:11235)    │   empty/err
   │ Playwright+JS    │─────┐
   └──────────────────┘     ▼
                      ┌──────────────────┐
                      │ Fetch raw HTML   │
                      │ (inline httpx)   │
                      └──────────────────┘
                              │
                              ▼
   ┌──────────────────┐         ok  ┌───────────────────┐
   │ Tier 3:          │─────────────│ Markdown returned │
   │ ReaderLM-v2      │             └───────────────────┘
   │ (Alex1:8083 GPU) │   empty/err
   │ 1.5B Q5_K_M      │─────┐
   └──────────────────┘     ▼
                      ┌──────────────────┐
                      │ JINA_API_KEY     │─────no ──▶  FetchUnavailable
                      │ set?             │
                      └──────────────────┘
                              │ yes
                              ▼
   ┌──────────────────┐         ok  ┌───────────────────┐
   │ Emergency:       │─────────────│ Markdown returned │
   │ Jina Reader API  │             └───────────────────┘
   │ (paid fallback)  │   err
   └──────────────────┘─────┐
                             ▼
                      FetchUnavailable("all tiers failed")
```

## Tier rationale

| Tier | Speed | VRAM | External | License | Handles JS | Notes |
|---|---|---|---|---|---|---|
| 1 Trafilatura | 50-300 ms | 0 | No | Apache-2 | No | Python lib, best on news/wiki/forums |
| 2 Crawl4AI | 2-6 s | 0 (CPU) | Alex2 | Apache-2 | Yes | Playwright Chromium, 4 GB RAM cap |
| 3 ReaderLM-v2 | 3-15 s | 1.4 GB | Alex1 | CC-BY-NC-4.0 | via raw HTML | Last resort for hostile HTML |
| Jina (emergency) | 2-5 s | 0 | r.jina.ai | commercial | Yes | Only when `JINA_API_KEY` set |

ReaderLM-v2's CC-BY-NC license is acceptable for our self-hosted
internal-use deployment (no paid API, no commercial resale). Revisit
if the bot ever serves a commercial endpoint.

## Service deployment

### Crawl4AI — Alex2

File: `deployment/alex2/docker-compose.alex2.yml` (commit 4808183).

```yaml
crawl4ai:
  image: unclecode/crawl4ai:0.8.5
  container_name: kyc-crawl4ai
  ports:
    - "10.200.0.2:11235:11235"
    - "127.0.0.1:11235:11235"
  environment:
    CRAWL4AI_API_TOKEN: ""
    MAX_CONCURRENT_TASKS: "4"
  volumes:
    - /dev/shm:/dev/shm
  deploy:
    resources:
      limits: { memory: 4G }
      reservations: { memory: 1G }
  healthcheck:
    test: ["CMD", "curl", "-fsS", "http://localhost:11235/health"]
```

Bring up:
```
ssh alex2
cd /data/kyc/deployment/alex2
docker compose -f docker-compose.alex2.yml up -d crawl4ai
curl http://localhost:11235/health   # {"status":"ok","version":"0.8.5"}
```

### ReaderLM-v2 — Alex1

File: `docker-compose.models.v2.yml` (commit 4eb09a0).

GGUF: `mradermacher/ReaderLM-v2-GGUF` Q5_K_M (1,285,492,832 bytes)
placed at `/data/models/gguf/ReaderLM-v2.Q5_K_M.gguf`.

Image: `ghcr.io/ggml-org/llama.cpp:server-cuda` (5.95 GB).

Bring up:
```
docker compose up -d readerlm
curl http://127.0.0.1:8083/health    # {"status":"ok"}
```

Context size is 131K (not the brief's 512K) to stay under the Alex1
VRAM budget while still handling any realistic HTML page.

## Rollback playbook

### Scenario: Crawl4AI service OOMs / crashes

Symptom: `kycai_crawl4ai_failures_total` spikes, Grafana alert
`Crawl4AI connection errors`.

1. SSH to Alex2, `docker logs --tail 200 kyc-crawl4ai`
2. If Playwright browser cache is corrupted:
   `docker compose -f docker-compose.alex2.yml restart crawl4ai`
3. If recurring OOM, halve `MAX_CONCURRENT_TASKS` in the compose env
   and recreate.
4. Full disable — set `CRAWL4AI_URL=http://unreachable:11235` in the
   bot's env. The cascade will skip Tier 2 and fall through to
   ReaderLM immediately (adds ~5 s latency worst case).

### Scenario: ReaderLM-v2 runaway VRAM

Symptom: Alex1 `nvidia-smi` shows kyc-readerlm near its 3-4 GB ceiling
while ctx-size allocations grow.

1. `docker logs --tail 100 kyc-readerlm | grep -i oom`
2. Hot-fix: `docker compose restart readerlm`. Fresh process starts
   with empty KV cache.
3. If repeating, edit `--ctx-size` down from 131072 → 65536 in
   `docker-compose.models.v2.yml` and recreate.
4. Full disable — set `READERLM_URL=http://unreachable:8083`; cascade
   will fall through to emergency Jina (requires `JINA_API_KEY`) or
   raise `FetchUnavailable`.

### Scenario: complete Phase 7A rollback

```bash
# Disable both self-hosted tiers:
# in root .env, set JINA_API_KEY=<real-key> — cascade will still go
# trafilatura → crawl4ai → readerlm → jina-emergency. Tiers 2 and 3
# will fail fast (unreachable) and jina serves the reply.
docker compose restart telegram-bot

# OR revert to the pre-Phase-7A code:
git checkout recovery-point-before-phase-7
docker compose restart telegram-bot
# This disables Trafilatura's Tier-1 primacy AND removes Crawl4AI /
# ReaderLM clients entirely.
```

## Cost comparison

Before (Jina):
- Jina Reader Free tier: 1000 requests/day
- Jina Reader Pro: $50-200/month per tier
- Geo-block incidents add brownouts even within quota

After (self-hosted):
- Alex2 Crawl4AI: 4 GB RAM (amortized across chat container)
- Alex1 ReaderLM-v2: 1.4 GB VRAM (out of 25 GB free post-vllm)
- ~0 W extra power draw when idle (Playwright hibernates)
- Network egress from Alex2 is the only variable cost — same as
  Jina was doing remotely

## Observability

New Prometheus metrics (commit 7cc23b5):

| Metric | Type | Labels | Notes |
|---|---|---|---|
| `kycai_crawl4ai_fetch_seconds` | Histogram | — | /md call latency |
| `kycai_crawl4ai_failures_total` | Counter | reason | empty_markdown, http_error, json_decode |
| `kycai_readerlm_latency_seconds` | Histogram | — | /v1/chat/completions latency |
| `kycai_readerlm_failures_total` | Counter | reason | http_*, ConnectTimeout, empty_content, bad_json |
| `kycai_fetch_backend_wins_total` | Counter | backend | trafilatura / crawl4ai / readerlm / jina |

Grafana dashboard update is deferred to Phase 7C (observability pass).

## Acceptance

- [x] `JINA_API_KEY` not required for normal operation (`.env.example`
      labels it OPTIONAL, bot starts with empty key)
- [x] `make test-all` green: 399 passed, 3 skipped (was 382 baseline)
- [x] +17 new unit tests across 3 test files
- [x] `/health` endpoints return 200 OK on both Alex2:11235 and Alex1:8083
- [x] `curl` round-trip HTML → Markdown on ReaderLM-v2 verified clean
- [ ] Grafana dashboard metrics flowing — deferred to Phase 7C
- [ ] P95 end-to-end latency under load — requires production smoke,
      left for Phase 7A live integration pass
