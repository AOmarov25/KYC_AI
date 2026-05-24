# 09 — Operations

> **Last updated:** 2026-04-23 · **Applies to:** `c3d0042`+

## Deployment procedure (api-v1 updates)

Single-instance service since Phase 11.6 decommissioned blue/green.
Each update expects ~30–60s of downtime during the force-recreate.
Full procedure: [docs/dr/runbooks/api-v1-deployment.md §5](../dr/runbooks/api-v1-deployment.md).

```bash
# 1. Snapshot (gate + backup)
bash scripts/pre_rebuild_snapshot.sh pre-api-v1-update

# 2. Build
docker compose build api-v1

# 3. Recreate (force, to defeat bind-mount inode trap)
docker compose up -d --force-recreate api-v1
sleep 30

# 4. Verify 3 layers
docker inspect kyc-api-v1-1 --format '{{.State.Health.Status}}'
curl -sf http://10.42.53.183:8001/api/v1/health
# External from a non-Mihomo client (phone mobile data):
#   curl -sf https://api.kycai.net/api/v1/health

# 5. If any layer fails, restore from snapshot + investigate
```

Same pattern for `telegram-bot`, `litellm-proxy`, `prometheus`,
`traefik`, etc. Always take a snapshot first.

The **bind-mount inode trap** is real and hit us multiple times:
editor tools write via atomic-rename → new inode → Docker bind-mount
caches the old inode → container sees stale file. `--force-recreate`
defeats this; `restart` does not. See CLAUDE.md §5.

## Backups

### Local hourly

`kyc-backup-cron-1` runs `pg_dump` every hour into
`/opt/kyc/logs/backups/postgres/hourly/`. Retention lives in the cron
script; typically ~72h on-host.

```bash
ls -lt /opt/kyc/logs/backups/postgres/hourly/ | head -5
```

### Offsite mirror

A systemd timer (`kycai-offsite-sync.timer`, every 15 min) rsyncs
new dumps to Alex2 at `/data/kyc/backups/kycai/postgres/hourly/`.
Metric exported to
`/opt/kyc/logs/metrics/kycai_offsite_sync.prom`:

```bash
cat /opt/kyc/logs/metrics/kycai_offsite_sync.prom | grep status
# kycai_offsite_sync_last_run_status 1  ← 1 means success
```

### Pre-rebuild snapshots

Separate from hourly — each invocation of
`pre_rebuild_snapshot.sh <tag>` creates a `kycai-pre-rebuild-
<timestamp>-<short-sha>.dump` in `logs/backups/postgres/pre-rebuild/`.
These are retained indefinitely for phase rollback reference.

### Monthly DR drill

APScheduler job `dr_drill_monthly` runs a full restore scenario
against a side database and validates. Results in
`logs/backups/dr-drills/`.

## Monitoring

### Prometheus

Scrape targets (13 jobs, 14+ alert rule groups). See
[prometheus/prometheus.yml](../../prometheus/prometheus.yml). Reload
config without restart:

```bash
curl -s -X POST http://localhost:9090/-/reload
```

Beware the **bind-mount inode trap for Prometheus config edits** —
after editing `prometheus.yml`, POST-reload often fails to pick up
changes because the container cached the old inode. Use
`docker compose up -d --force-recreate prometheus` instead. Existing
rule-file edits (under `prometheus/rules/*.yml`) usually reload
cleanly because Prometheus watches the directory.

### Grafana

Dashboards at `http://<alex1>:3000`. Provisioned via
[grafana/dashboards/](../../grafana/dashboards/) + YAML provider at
[grafana/provisioning/dashboards/](../../grafana/provisioning/dashboards/).
Naming convention: `phase-<N>-<topic>.json` for phase-driven work.

Default admin password: **currently `kycsessiond`** (Phase 7B/Session D
temporary rotation). Pending rotation — see
[12-known-gotchas.md](12-known-gotchas.md).

### Alertmanager

Routes to Telegram via the bot token. Configuration at `alertmanager/`.
Quiet hours and severity routing handled in its config.

### Key metrics

| Namespace | What it watches |
|---|---|
| `kycai_requests_total` | LLM request count, by model_role |
| `kycai_api_requests_total` | HTTP traffic, by route/method/status |
| `kycai_telegram_requests_total` | Bot commands, by handler/update_type/status |
| `kycai_billing_*` | Phase 11 billing ops + errors |
| `kycai_invoices_*` / `kycai_plan_upgrades_total` / `kycai_api_keys_*` | Phase 12 commerce |
| `probe_success` | blackbox-exporter HTTP probes (api-v1, vault, litellm-proxy) |
| `container_last_seen` | cadvisor — **note:** no `name` label on this host (see gotchas) |

## APScheduler — inspecting jobs

```bash
# All 7 jobs + next run times
docker exec kyc-postgres-1 psql -U kycai -d kycai \
  -c "SELECT id, next_run_time FROM apscheduler_jobs ORDER BY next_run_time;"

# Job body (pickled) — advanced:
docker exec kyc-postgres-1 psql -U kycai -d kycai \
  -c "SELECT id, trigger FROM apscheduler_jobs WHERE id = 'backup_postgres_hourly';"
```

Runtime logs: `docker logs kyc-telegram-bot-1 | grep apscheduler` or
`docker logs kyc-api-v1-1 | grep apscheduler`, depending on which
container owns the job.

## Rate limiter inspection

```bash
# Current counters for a user
docker exec kyc-redis-1 redis-cli get rate:rpm:$TID
docker exec kyc-redis-1 redis-cli get rate:rpd:$TID
docker exec kyc-redis-1 redis-cli get rate:tpd:$TID
docker exec kyc-redis-1 redis-cli ttl rate:rpm:$TID

# Vault-API counters (by api-key UUID)
docker exec kyc-redis-1 redis-cli keys "rate:vault_api:*"

# Reset a user's counters (emergency only — usually a bug elsewhere):
docker exec kyc-redis-1 redis-cli del rate:rpm:$TID rate:rpd:$TID rate:tpd:$TID
```

## LiteLLM + vLLM health

```bash
# LiteLLM proxy health
curl -sf http://localhost:4000/health/liveliness

# vLLM model health (inside the network)
docker exec kyc-litellm-proxy-1 curl -sf http://vllm-reasoning:8000/health
docker exec kyc-litellm-proxy-1 curl -sf http://vllm-coder:8000/health

# Quick sanity completion
docker exec kyc-litellm-proxy-1 python3 /app/config.yaml  # irrelevant, just example
# Proper way: from within a service container, use the LLMClient:
docker exec kyc-telegram-bot-1 python3 -c "
import asyncio
from kycai.llm.lite_client import LiteLLMClient
client = LiteLLMClient()
print(asyncio.run(client.health()))
"
```

## Log locations

- **Docker stdout per container** — `docker logs <name>`. Default
  json-file driver; rotation configured at Docker daemon level.
- **APScheduler runs** — in the container log of whichever service
  owns the jobstore (usually bot).
- **Backup activity** — `logs/metrics/*.prom` + backup files at
  `logs/backups/`.
- **Phase closure reports** — `logs/phase-<N>-complete.md`.
- **Pre-departure state** — `logs/pre-departure-state.md` (the
  operator's trip snapshot).

## Common "why is X broken" checks

| Symptom | Likely cause | First check |
|---|---|---|
| `api.kycai.net` returns 502 externally | Tunnel daemon on operator host down, or ingress misconfigured, or ZT peering broken | [docs/dr/runbooks/tunnel-infrastructure.md §3](../dr/runbooks/tunnel-infrastructure.md) |
| `api-v1` unhealthy locally | tiktoken BPE hang (DNS override missing) or LiteLLM unreachable | `docker logs kyc-api-v1-1 --tail 100` |
| Bot not responding | Polling stuck, Telegram token rotated, or proxy config issue | `docker logs kyc-telegram-bot-1 --tail 100 | grep polling` |
| Alerts firing after a commit | New/changed rules plus Prometheus didn't reload fully | `docker compose up -d --force-recreate prometheus` |
| Grafana dashboard empty | Prometheus data source not configured, or UID mismatch | Dashboards → Settings → Datasource |
| APScheduler count drops | A migration or feature unregistered a job | `docker exec kyc-postgres-1 psql -U kycai -d kycai -c "SELECT id FROM apscheduler_jobs;"` |
| Rate limiter blocks a legitimate user | Counters out of sync with TTL | `docker exec kyc-redis-1 redis-cli keys 'rate:*'` |

## See also

- [docs/dr/runbooks/](../dr/runbooks/) — full runbook library
- [10-dr-and-incidents.md](10-dr-and-incidents.md) — incident response
- [12-known-gotchas.md](12-known-gotchas.md) — things to watch for
