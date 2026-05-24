# Two-server deployment matrix — 2026-04-20

## Alex1 (primary, NVIDIA Blackwell, this host)

23 running containers, all on kyc-internal bridge or host network.

| Service | Status | Image/Version | Notes |
|---|---|---|---|
| kyc-telegram-bot-1 | Up 45m healthy | kycai-telegram:latest | aiogram polling via Mihomo |
| kyc-api-blue-1 | Up 26m **unhealthy** | kycai-api:blue | pre-existing, not regression |
| kyc-api-green-1 | Up 26m **unhealthy** | kycai-api:green | pre-existing |
| kyc-litellm-proxy-1 | Up 24h | ghcr.io/berriai/litellm:main-latest | |
| kyc-vllm-reasoning | Up 9h healthy | vllm-openai:cu130-nightly | Qwen3.6 35B NVFP4 |
| kyc-vllm-coder | Up 9h healthy | vllm-openai:cu130-nightly | Qwen3-Coder FP8 |
| kyc-searxng | Up 6h healthy | searxng:2026.4.17-e8299a4c3 | cap-hardened |
| kyc-valkey | Up 6h healthy | valkey:8-alpine | SearXNG cache |
| kyc-redis-1 | Up 2d healthy | redis:7-alpine | bot state |
| kyc-postgres-1 | Up 2d healthy | pgvector/pgvector:pg16 | |
| kyc-grafana-1 | Up 2d | grafana:11.1.4 | |
| kyc-prometheus-1 | Up 25m | prom/prometheus:latest | recreated for scrape config |
| kyc-pushgateway | Up 27m | prom/pushgateway:v1.10.0 | NEW — Phase 6A |
| kyc-eval-cron | Up 47m | mcuadros/ofelia:latest | NEW — Phase 6A daily 06:00 UTC |
| kyc-alertmanager-1 | Up 25h | prom/alertmanager:latest | |
| kyc-cadvisor-1 | Up 2d healthy | cadvisor:v0.49.1 | |
| kyc-node-exporter-1 | Up 2d | prom/node-exporter:v1.8.2 | |
| kyc-postgres-exporter-1 | Up 2d | prom-community/postgres-exporter:v0.15.0 | |
| kyc-blackbox-exporter-1 | Up 2d | prom/blackbox-exporter:v0.25.0 | |
| kyc-traefik-1 | Up 2d | traefik:v2.10 | port 80 only |
| kyc-vault-1 | Up 2d | hashicorp/vault:1.17 | |
| kyc-kafka-1 | Up 2d | redpanda:v24.2.8 | unused by runtime paths (see events/) |
| kyc-backup-cron-1 | Up 2d | backend.Dockerfile | |

## Alex2 (secondary, AMD RDNA3, reached via ssh alex2)

1 container — single-purpose chat inference host.

| Service | Status | Image | Notes |
|---|---|---|---|
| kyc-llamacpp-chat | Up 25h healthy | kycai/llamacpp-rocm:latest | Qwen3.6 GGUF Q4_K_M |

## Drift findings

- **None critical.** All 23 Alex1 services + 1 Alex2 service are declared + running.
- `kyc-pushgateway` container_name doesn't match compose service name
  (`prometheus-pushgateway`) — cosmetic; discovery tooling unaffected.
- Both `api-blue` / `api-green` containers report `unhealthy` — healthcheck
  calls an endpoint that makes an OpenAI request with a short timeout;
  this has been reported unhealthy pre-6A and is a **pre-existing** issue
  orthogonal to the bot path. Not in INT-1 scope.

## Ports

Host-bound:
- `127.0.0.1:8888` → kyc-searxng (SearXNG JSON API, localhost-only by design)
- `0.0.0.0:80` → kyc-traefik-1 (no TLS on host; Cloudflare/ZeroTier sidecar elsewhere)
- `0.0.0.0:4000` → kyc-litellm-proxy-1 (LLM router)
- `0.0.0.0:6379` → kyc-redis-1 (internal bridge would suffice; see finding)
- `0.0.0.0:9108` → kyc-telegram-bot-1 (Prom metrics)

No stealth ports. `redis:6379` on 0.0.0.0 is worth flagging as a LOW-risk
hardening item (bind to kus-internal only).

## .env critical keys — all present

```
TELEGRAM_BOT_TOKEN        OK (46 chars)
ADMIN_TELEGRAM_IDS        OK (20 chars)
JINA_API_KEY              OK (65 chars)
SEARXNG_BASE_URL          OK
TELEGRAM_PROXY_URL        OK (Mihomo on host)
REDIS_URL                 OK
SEARCH_PROVIDER_ORDER     OK
LITELLM_PROXY_URL         OK
LITELLM_MASTER_KEY        OK (64 chars)
```

Missing but with code defaults (not a blocker):
```
TOOLS_QUOTA_SEARCH_DAILY  unset → code default 20
TOOLS_QUOTA_FETCH_DAILY   unset → code default 30
TOOLS_QUOTA_ADMIN_DAILY   unset → code default 200
```

## Cron / timers

- `kyc-eval-cron` (ofelia sidecar) registers `phase-6a-eval` job at
  `0 6 * * *` via docker labels on kyc-telegram-bot-1.
- No host systemd timers specific to kycai (ok — all scheduled work
  is container-scoped).
