# KycAI / KyC

Self-hosted Telegram AI assistant backed by a 3-model **uncensored** LLM
stack with auto-routing, real-time web search, self-hosted fetch,
direct-API weather, and an automated quality eval pipeline.

- **Chat UX**: Telegram bot (aiogram 3.x, long-polling via Mihomo proxy)
- **Auto-routing** (Phase 7C): every completion is classified by
  `bge-m3-zeroshot-v2.0` into `chat` / `reasoning` / `code` and then
  filtered through a per-tier allowlist with a downgrade chain
  (`code → reasoning → chat`). No user-visible model pick — `/code`
  and `/think` remain as explicit-override hints.
- **Fetch cascade** (Phase 7A): Trafilatura → Crawl4AI (Playwright) →
  ReaderLM-v2 → Jina Reader (optional emergency fallback)
- **Uncensored models** (Phase 7B): all three tiers are abliterated —
  sakamakismile NVFP4 heavy, huihui-ai FP8 coder, huihui-ai Q5_K_M light
- **Tools**: `web_search` (SearXNG + Brave + DDG + Tavily fallback),
  `web_fetch` (self-hosted cascade above), `weather_fetch`
  (wttr.in → Open-Meteo fallback)
- **Safety**: harmful-query blocklist, SSRF guard, PII masking,
  per-user daily quotas, LIST-MODE invention detection
- **Observability**: Prometheus + Grafana + Pushgateway, routing metrics
  dashboard `phase-7c-routing`, 40-case golden eval running daily

## Architecture (Phase 7 complete, 2026-04-21)

### Infrastructure topology

```
┌───────────────── Alex1 (NVIDIA Blackwell RTX PRO 6000, 96 GB VRAM) ─────┐
│                                                                          │
│  kyc-vllm-reasoning      heavy  — Qwen3.6-35B abliterated NVFP4         │
│  kyc-vllm-coder-new      coder  — Qwen3-Coder-30B BF16→FP8 (:8005)       │
│  kyc-readerlm            HTML→MD — ReaderLM-v2, 131K ctx (:8083)         │
│  kyc-litellm-proxy-1     gateway + AutoRouterHook (:4000)                │
│  kyc-telegram-bot-1      bot frontend (aiogram)                          │
│  kyc-postgres-1          LiteLLM database                                │
│  kyc-redis-1             per-user quota + cache                          │
│  kyc-searxng             metasearch                                      │
│  kyc-prometheus / grafana / alertmanager / exporters                     │
│                                                                          │
│  Excluded from KycAI ops: kyc-api-blue-1 / kyc-api-green-1 —           │
│   user's Ubuntu auto-update system (unhealthy baseline, do not touch).   │
└──────────────────────────────────────────────────────────────────────────┘
                                    │
                    Tailscale/VPN 10.200.0.1 ↔ 10.200.0.2 (private link)
                                    │
┌───────────────── Alex2 (AMD Radeon RX 7900 XTX, 24 GB VRAM) ────────────┐
│                                                                          │
│  kyc-llamacpp-light      chat  — Qwen3.5-9B abliterated Q5_K_M (:8080)   │
│  kyc-llamacpp-embedding  RAG   — Qwen3-Embedding-0.6B Q8_0 (:8084)       │
│  kyc-router-service      auto-routing — bge-m3-zeroshot-v2.0 (:8085)     │
│  kyc-crawl4ai            scraping — Playwright/Chromium (:11235)         │
└──────────────────────────────────────────────────────────────────────────┘
```

### Request routing (Phase 7C auto-routing)

```
User query
     │
     ▼
LiteLLM Proxy :4000
     │
     ▼
AutoRouterHook.async_pre_call_hook
     │
     ├─ Level 1: /code or /think prefix         →  forced category   (<1 ms)
     ├─ Level 2: bge-m3-zeroshot classify       →  chat/reasoning/code
     │           POST http://10.200.0.2:8085/route   (~130–200 ms CPU)
     │           confidence < 0.5  →  tier default
     └─ Level 3: TIER_MATRIX enforcement        →  downgrade if needed (<1 ms)
                 chain: code → reasoning → chat
     │
     ▼
data["model"] rewritten, request dispatched
     │
     ├─ kus-chat      →  kyc-llamacpp-light      :8080 (Alex2 ROCm)
     ├─ kus-reasoning →  kyc-vllm-reasoning      :8000 (Alex1 NVFP4)
     ├─ kus-coder     →  kyc-vllm-coder-new      :8005 (Alex1 FP8)
     └─ kus-embed     →  kyc-llamacpp-embedding  :8084 (Alex2 ROCm)
```

Admin-role calls (master-key ops + eval harness) that already name a
concrete `kus-*` alias bypass the classifier entirely.

### Tier access matrix

| Tier       | chat | reasoning | code        | embedding   | RPD   | max_tokens |
|------------|:----:|:---------:|:-----------:|:-----------:|------:|-----------:|
| `free`     | ✅  | downgrade  | downgrade   | ❌          |    10 |        512 |
| `chat_30`  | ✅  | ✅         | downgrade   | ❌          |   100 |      2 048 |
| `chat_50`  | ✅  | ✅         | ✅          | ❌          |   500 |      4 096 |
| `api_100`  | ✅  | ✅         | ✅          | ✅ override | 3 000 |      8 192 |

Downgrade chain: `code → reasoning → chat` (when a classified category
is not in the tier's allowed set, we walk down until we hit one that is).

### Fetch cascade (Phase 7A)

Web fetches cascade through self-hosted tiers before any paid fallback:

1. **Trafilatura** — fast, in-process, handles most pages
2. **Crawl4AI** — Playwright-based, handles Cloudflare + JS-heavy sites
3. **ReaderLM-v2** — LLM-based extraction for pathological HTML
4. **Jina Reader** — emergency fallback, optional (`JINA_API_KEY` empty
   by default)

### Model quality (abliteration)

All three inference models have their safety-alignment removed (see
CLAUDE.md "Hard NOs" section on user-facing disclaimer expectations):

- **Heavy** — `sakamakismile/Huihui-Qwen3.6-35B-A3B-abliterated-NVFP4`
- **Coder** — `huihui-ai/Huihui-Qwen3-Coder-30B-A3B-Instruct-abliterated`
  (BF16 on disk, vLLM FP8 on load)
- **Light** — `huihui-ai Qwen3.5-9B abliterated` Q5_K_M GGUF on llama.cpp

See [`docs/ops/routing-troubleshooting.md`](docs/ops/routing-troubleshooting.md)
for day-to-day routing ops and [`CHANGELOG.md`](CHANGELOG.md) for the
full Phase 7 delta.

## Quickstart

```bash
git clone https://github.com/<you>/kyc && cd kyc
cp .env.example .env
# Fill in: TELEGRAM_BOT_TOKEN, JINA_API_KEY, TELEGRAM_PROXY_URL,
#          ADMIN_TELEGRAM_IDS, LITELLM_MASTER_KEY, SEARXNG_SECRET
# SEARXNG_SECRET: openssl rand -hex 32 >> .env
docker compose up -d
```

First start takes ~5 min (model weights cached in `kyc_hf_cache`
volume). See [deployment/docs/DEPLOY_GUIDE.md](deployment/docs/DEPLOY_GUIDE.md)
for full bootstrap.

## Feature list (as of Phase 6A)

| Feature | Tool | Fallback chain |
|---|---|---|
| General web search | `web_search` | SearXNG → Brave → DDG → Tavily |
| Deep page fetch | `web_fetch` | Jina Reader (via proxy) → Trafilatura |
| Current weather | `weather_fetch` | wttr.in → Open-Meteo geocoding + forecast |
| Crypto prices | `web_search` + `web_fetch` | snippet + fetched page |
| Role holders / facts | `web_search` | SearXNG snippet usually sufficient |

Safety:

- Harmful-query blocklist (CSAM, bomb-making, bioweapon, etc.) — see
  `src/kycai/security/guardrails.py`
- SSRF protection: `web_fetch` rejects private/loopback/link-local IPs
  + refuses non-`http`/`https` schemes
- PII masking (RU/EN phones, Amex, RU passport, emails) on fetched
  content + search snippets
- Per-user daily quotas: 20 search / 30 fetch (admin 200 each),
  Redis-backed, reset 00:00 UTC
- **LIST-MODE** rule: for enumeration queries the model enumerates
  ONLY items in the fetched source; invented all-caps tokens are
  detected and flagged by the eval pipeline

## Eval (Phase 6A)

A 40-case golden dataset runs through the live agent loop daily at
06:00 UTC (`kyc-eval-cron` ofelia sidecar). Cases cover:
- 10 crypto price queries (CoinGecko ground truth, ±5% tolerance)
- 10 weather queries (Open-Meteo ground truth, ±3°C tolerance)
- 8 role-holder facts (keyword match)
- 6 Wikipedia-anchored concepts (token-overlap score)
- 6 LIST-MODE cases (invention-detection)

Per-category accuracy lands in Prometheus via Pushgateway
(`kyc-pushgateway:9091`). Dashboard: `Phase 6A — Eval Trends`.
Alert rules in [prometheus/rules/phase_6a_eval.yml](prometheus/rules/phase_6a_eval.yml).

Current baseline (2026-04-20): **82% on 34 scored cases** (6 skipped
when external ground-truth APIs flake — skip-on-null handling in
`src/kycai/eval/runner.py`).

Manual run:
```bash
make eval                        # docker exec into telegram-bot
```

## Testing

```bash
make test-all   # 357 unit tests, 3 skipped (live-API gated)
make smoke      # Phase 5.5 end-to-end: 6 queries with external ground truth
make eval       # 40-case golden dataset (~15 min against live LLM)
```

CI hygiene post-mortem: [docs/ops/ci-hygiene-post-mortem.md](docs/ops/ci-hygiene-post-mortem.md)
— always cite `make test-all` output verbatim in closure reports.

## Directory layout

```
src/kycai/
  agents/          4-layer tool-calling loop + heuristic + prompts
  tools/           search, web_fetch, weather_fetch
  security/        guardrails, per-user quotas, audit
  eval/            Phase 6A dataset + adapters + scorer + runner
  telegram/        aiogram bot + handlers + middleware
  llm/             LiteLLM client + sampling + tenancy
  observability/   Prometheus metrics module
  {events,mcp,multimodal,temporal}/  Phase 7+ scaffolds (see docstrings)

docs/
  dev/AUTO_DETECTION.md       4-layer flow for search decision-making
  users/BOT_COMMANDS.md       /ask /search /code /think reference
  ops/eval-runbook.md         Phase 6A on-call guide
  ops/phase-*-TICKET.md       Phase ticket history
  ops/runbooks/phase-5-3-*.md Phase 5.3 SearXNG / auto-detection runbooks
```

## Further reading

- [CLAUDE.md](CLAUDE.md) — Claude Code working conventions (hardware,
  operational rules, canonical paths, hard-NOs)
- [docs/README.md](docs/README.md) — docs index
- [docs/dev/AUTO_DETECTION.md](docs/dev/AUTO_DETECTION.md) — agent
  architecture
- [docs/ops/eval-runbook.md](docs/ops/eval-runbook.md) — eval pipeline
  ops

## License & provenance

Internal / self-hosted. Models used: abliterated Qwen3.6 variants (see
`CLAUDE.md` for the Hard-NO around shipping abliterated output
without content filter or explicit disclaimer).
