# 10 — Disaster Recovery and Incidents

> **Last updated:** 2026-04-23 · **Applies to:** `c3d0042`+

When something breaks, start here.

## Runbook index

Canonical runbooks live under [docs/dr/runbooks/](../dr/runbooks/).
One-line summary of each:

| Runbook | Covers |
|---|---|
| [api-v1-deployment.md](../dr/runbooks/api-v1-deployment.md) | Deploying and rolling back the Phase 11 / 11.6 api-v1 service on Alex1 |
| [tunnel-infrastructure.md](../dr/runbooks/tunnel-infrastructure.md) | The Cloudflare Tunnel fronting `api.kycai.net`, operator-managed host; emergency procedures for 502, tunnel host down, ZT peering broken |
| [external-diagnostics.md](../dr/runbooks/external-diagnostics.md) | Four methods to probe `api.kycai.net` from outside the Mihomo-poisoned Alex1 network |
| [db-corruption.md](../dr/runbooks/db-corruption.md) | Postgres corruption detection + triage |
| [db-restore.md](../dr/runbooks/db-restore.md) | Restoring Postgres from a backup |
| [full-alex1-loss.md](../dr/runbooks/full-alex1-loss.md) | Worst case: Alex1 is gone, rebuild |
| [vault-corruption.md](../dr/runbooks/vault-corruption.md) | Vault (HashiCorp) state loss |
| [silent-truncate-alembic.md](../dr/runbooks/silent-truncate-alembic.md) | Phase 9C incident — never again |
| [deployment.md](../dr/runbooks/deployment.md) | General deploy-time safety |

Plus:

- [docs/dr/decommission-log.md](../dr/decommission-log.md) — chronological record of services removed (Phase 11.6 blue/green is the first entry)
- [docs/dr/emergency-contacts.md](../dr/emergency-contacts.md) — operator + secondary + provider contact template (Phase 11.5.2; fields mostly placeholder until operator fills)

## Monthly DR drill

Automated via APScheduler job `dr_drill_monthly`. It exercises a full
restore from the most recent pre-rebuild snapshot into a side
database and validates schema + row counts. Results land at
`logs/backups/dr-drills/`.

If the drill fails, Alertmanager fires `DRDrillFailed` → Telegram
channel. Investigate by reading the drill log and comparing against
the expected row-count thresholds in the drill script.

## Restoring Postgres from a snapshot

### Which snapshot?

```bash
# Most recent hourly
ls -lt /opt/kyc/logs/backups/postgres/hourly/ | head -3

# Most recent pre-rebuild (tagged, typically cleaner rollback points)
ls -lt /opt/kyc/logs/backups/postgres/pre-rebuild/ | head -5
# Filename format:
#   kycai-pre-rebuild-20260423-010227-a086d34.dump
#   → UTC timestamp + short-SHA of the commit at snapshot time
```

### Restore procedure

```bash
# 1. Stop writers
docker compose stop telegram-bot api-v1

# 2. Drop and recreate the DB, then restore
docker exec kyc-postgres-1 psql -U kycai -d postgres \
  -c "DROP DATABASE kycai; CREATE DATABASE kycai OWNER kycai;"

docker exec -i kyc-postgres-1 pg_restore \
  -U kycai -d kycai --no-owner < <snapshot-file>

# 3. Verify
docker exec kyc-postgres-1 psql -U kycai -d kycai \
  -c "SELECT count(*) FROM apscheduler_jobs;"  # → 7
docker exec kyc-postgres-1 psql -U kycai -d kycai \
  -tAc "SELECT version_num FROM alembic_version"  # matches snapshot's SHA

# 4. Start writers back
docker compose up -d telegram-bot api-v1
bash scripts/alembic_sanity.sh
```

Full flow: `scripts/restore_postgres.sh` encapsulates steps 1–3. See
[docs/dr/runbooks/db-restore.md](../dr/runbooks/db-restore.md).

## Common incidents + quick fixes

| Incident | Fix |
|---|---|
| `ApiV1HealthProbeFailing` firing | `docker logs kyc-api-v1-1 --tail 100` — if tiktoken ConnectTimeout → DNS override must be in compose (confirm `dns: [1.1.1.1, 8.8.8.8]`); if unrecoverable, recreate |
| `api.kycai.net` 502 externally | Phase 11.5.2 tunnel runbook §3 — usually operator-host cloudflared down; operator restart |
| `InvoicePaymentStuck` firing | Payment provider config drift; compare wallet in `.env` vs what user sees via `/subscribe` |
| `PaymentWebhookFailures` firing | HMAC secret drift between provider and `.env`; re-set `PAYMENTS_USDT_WEBHOOK_SECRET` and reconfigure provider |
| `TierUpgradeFailures` firing | A paid invoice resolved to a plan the `user_plan` enum doesn't have (zeroclaw before enum extension); manual fix: `UPDATE users SET plan='pro' WHERE id=…;` + INSERT a subscription_events row |
| `BackupTypeNeverSucceeded*` | Cron didn't run or rsync failed; check `kyc-backup-cron-1` logs + `kycai-offsite-sync.timer` |
| Stack won't come up after `docker compose up -d` | Migrations failing → check `docker logs kyc-telegram-bot-1` for alembic errors; DB cold-start race → retry |
| Postgres CPU pegged | Run `pg_top` or slow-query log; commonly a RAG query without HNSW index; check `note_chunks` has its pgvector index |
| Grafana login fails | Admin password is `kycsessiond` (Session D temporary — rotation pending) |

## Escalation

**Tier 1 — automated:** Alertmanager → Telegram channel. Operator
sees immediately.

**Tier 2 — operator self-triage:** runbooks above, Grafana
dashboards, `logs/phase-*-complete.md` for recent-change context.

**Tier 3 — operator + secondary:** Phase 11.5.2 escalation tree in
[docs/dr/emergency-contacts.md](../dr/emergency-contacts.md) — fields
are placeholder today until operator completes the template. Without
that, bus-factor is 1.

**Tier 4 — data-loss / security event:** rotate credentials
immediately without waiting for approval, document in
`logs/security-incident-<date>.md`, notify operator on return.

## How to read a `pre_rebuild_snapshot.sh` output

Typical output:

```
[pre_rebuild] HH:MM:SSZ running alembic sanity gate
[alembic_sanity] ... DB head=<X> | disk head=<X>
[alembic_sanity] ... PASS: DB is at disk head
[pre_rebuild] ... dumping to /opt/kyc/logs/backups/postgres/pre-rebuild/<filename>.dump
[pre_rebuild] ... snapshot OK: <filename>.dump (<bytes> bytes)
[pre_rebuild] ... recreating services: <tag>
no such service: <tag>
```

The `no such service: <tag>` line is **benign** — the script passes
the tag both as snapshot suffix and as a compose service name to
recreate, but the compose "recreate" step doesn't find a service with
that name. Historical artefact. The snapshot itself is already
written before this line; exit code is 0.

## Rollback without restore (code-only)

If the issue is code, not data:

```bash
# Revert the most recent commit + rebuild touched services
git revert --no-commit HEAD
git commit -m "revert: <reason>"
docker compose build <service>
docker compose up -d --force-recreate <service>
```

For multi-commit phase rollback, use `git revert <old-sha>..HEAD`
(note the .. — that's exclusive of old-sha).

## See also

- [09-operations.md](09-operations.md) — normal-path deploy + observe
- [11-security-model.md](11-security-model.md) — for security incidents
- [12-known-gotchas.md](12-known-gotchas.md) — catalog of "we've seen this before"
