# Phase 9C Handoff — Subphase 9C Complete, Awaiting 9D

**Created:** 2026-04-22
**Previous session:** Claude Code autonomous Subphase 9C
**Last SHA:** `b7a11eb` on `master`
**Base brief:** [`docs/ops/phase-9-autonomous-brief.md`](phase-9-autonomous-brief.md)
**Previous handoff:** [`docs/ops/phase-9B-HANDOFF.md`](phase-9B-HANDOFF.md)
**Status:** Subphase 9C complete. Subphase 9D (disaster-recovery runbooks) pending.

---

## ✅ Subphase 9C — Monitoring Depth

5 commits, all green on `make test-all`.

| SHA | Commit | Tests delta |
|-----|--------|-------------|
| `d7479a6` | feat(obs): business metrics exporter service on :9201 | +15 |
| `47d52ac` | feat(obs): router performance metrics enrichment | +7 |
| `6514528` | feat(obs): RAG quality metrics | +3 |
| `cebf3f7` | feat(obs): Grafana business dashboard | 0 |
| `b7a11eb` | feat(alerts): Phase 9 operational alerts | 0 |

Baseline suite: **711 → 736 passed, 3 skipped** (+25 unit tests, 0 failures).
End-of-Phase-9 target was 670–690; we're at 736 with 9D still to land.

---

## What landed

### New Docker service

- **`kyc-metrics-exporter`** on `:9201` — standalone Python daemon
  (`monitoring/metrics-exporter/exporter.py`) that scrapes Postgres on a
  60-second loop and publishes 20 business gauges + 3 exporter
  self-monitoring metrics. Runs in a 160 MB `python:3.12-slim` image
  with `asyncpg` + `prometheus-client`, no bot code imported. Forces
  `SET TRANSACTION READ ONLY` per session as a belt-and-braces against
  accidental DML with the full `kycai` role.

### New Prometheus metrics (26 total)

Population / growth / revenue (from the exporter):

- `kycai_users_total{plan}`
- `kycai_users_active_7d{plan}`, `_active_30d{plan}`
- `kycai_users_new_24h_total`, `_7d_total`, `_30d_total`
- `kycai_users_pro_ratio`
- `kycai_vault_notes_active_total{plan}`, `_soft_deleted_total{plan}`
- `kycai_vault_notes_size_bytes{plan}`
- `kycai_vault_users_with_notes_total{plan}`
- `kycai_vault_chunks_total`, `_embedded_total`, `_pending_total`
- `kycai_revenue_estimate_monthly_usd` (+ `_per_plan{plan}`)
- `kycai_exporter_last_success_timestamp`, `_scrape_duration_seconds`,
  `_scrape_errors_total{error_type}`

Router (from the in-process LiteLLM AutoRouterHook):

- `kycai_router_tier_downgrades_total{tier, from_category, to_category}`
- `kycai_router_explicit_overrides_total{command, tier}`
- `kycai_router_category_distribution_total{category}`

RAG quality (from the bot process):

- `kycai_vault_search_empty_results_total{tier}`
- `kycai_vault_search_top_score{tier}` (histogram, buckets 0.001–1.0)
- `kycai_vault_index_backlog_size` (gauge, unlabelled; set per run
  by `rag_reindex_repair`)

### New Grafana dashboard

- **`KycAI — Phase 9 Business`** (uid `phase-9-business`) provisioned
  from `grafana/dashboards/phase-9-business.json`. 28 panels in four
  sections: top-row KPIs (total users / MAU / WAU / new / paid ratio /
  MRR), user growth + plan mix, vault adoption with indexer-backlog
  tile, and a router + operations row (category distribution,
  explicit-override rate, tier downgrades, backup freshness, exporter
  health).

### New alert rules

`prometheus/rules/phase_9_ops.yml` — 10 rules in four groups:

| Group | Rule | Trigger |
|---|---|---|
| phase9.backup_ops | BackupFailed | pg_dump `last_success` older than 2h |
| phase9.backup_ops | VaultBackupFailed | vault tarball older than 48h |
| phase9.backup_ops | BackupVerifyFailed | latest monthly drill returned failure |
| phase9.backup_ops | BackupVerifyStale | no drill in > 35 days (cold-start guard) |
| phase9.job_ops | RetentionJobStalled | daily purge counter flat for 48h |
| phase9.job_ops | OrphanFilesHigh | > 100 files without DB row |
| phase9.job_ops | RAGIndexBacklogGrowing | > 20 pending notes for 12h |
| phase9.business | UserGrowthAnomaly | 24h signup delta > 50 in 1h |
| phase9.business | MetricsExporterStale | no scrape in > 10 min |
| phase9.infrastructure | Alex2DiskFilling | /data on Alex2 < 20% free |

All 10 validated via `promtool check rules`, all `health=ok` and
`state=inactive` on the live stack.

---

## Live state (verified at `b7a11eb`)

```text
metrics-exporter:9201 health=up
Prometheus targets up=18 down=0
kycai_users_total{plan="free"}=1, {plan="pro"}=1
kycai_vault_notes_active_total{plan="free"}=2, {plan="pro"}=10
kycai_vault_chunks_total=4, _embedded_total=4, _pending_total=0
kycai_revenue_estimate_monthly_usd=20
kycai_exporter_last_success_timestamp=alive, cadence 60s
Grafana provisioning picked up phase-9-business dashboard
10/10 alert rules inactive, all health=ok
```

APScheduler job count unchanged at **6** (Phase 9A + 9B jobs still live;
9C added no new jobs).

---

## ⚠️ Incident during 9C — data loss and recovery

Recreating `kyc-telegram-bot-1` during commit 11 triggered Alembic
upgrades `0007_user_notes` and `0008_note_chunks` even though those
tables already existed with live data. The migrations' `create_table`
calls silently cleared:

- `users`: 2 → 0
- `user_notes`: 12 → 0
- `note_chunks`: 4 → 0

Why the `alembic_version` row said `0006` while the `0007/0008`-shaped
tables were in place is unresolved and should be investigated in 9D:
see **Open item 1** below.

**Recovery took ~2 minutes** using the Phase 9B hourly dump:

```bash
docker cp /opt/kyc/logs/backups/postgres/hourly/kycai-20260422-001514.dump \
  kyc-postgres-1:/tmp/prephase9c.dump
docker exec kyc-postgres-1 pg_restore --data-only --disable-triggers \
  --no-owner --no-privileges -U kycai -d kycai \
  -t users -t user_notes -t note_chunks /tmp/prephase9c.dump
```

Row counts post-restore match Phase 9B `backup_verify.sh` baseline
(users=2/2, user_notes=12/12). Phase 9B saved Phase 9C — worth
calling out as the first production win for the new backup
infrastructure.

---

## Known limitations / deviations from brief

1. **The brief asked for `kycai_router_category_distribution` but we
   landed it as `_total` suffixed** (counter convention). Dashboards
   and tests reference the suffixed name.
2. **`kycai_vault_index_backlog_size` is a gauge without labels**,
   not per-tier. The `rag_reindex_repair` job owns one number because
   the JOIN needed to break it down by tier would substantially widen
   the repair-job SQL. Dashboards currently show the unlabelled total.
3. **`scripts/dr/` not touched.** The brief's commit 13 mentioned
   routing alerts to the Session-B Telegram receiver — verified
   Alertmanager already matches on `severity=critical/warning` so no
   config change was needed.

---

## 📋 Remaining work (9D, ~5 commits)

### Subphase 9D — disaster recovery (commits 14-18)

14. `docs(dr): operational runbooks structure` — `docs/dr/` scaffolding
    (README, runbooks/, contacts.md, rto-rpo.md)
15. `docs(dr): db-restore runbook with verification` — *use the actual
    recovery procedure documented above; we have a real-world success
    case to reference*
16. `docs(dr): db-corruption, vault-corruption, full-alex1-loss
    runbooks`
17. `feat(dr): quarterly drill automation` — `scripts/dr_drill.sh` +
    `dr_drill_last_success_timestamp` gauge (alert rule in 9C already
    reserves `BackupVerifyStale` pattern)
18. `docs(dr): rto-rpo.md + incident template` — formalise today's
    incident as the first `docs/dr/incidents/` entry

### Open items for 9D session to resolve

1. **Investigate why `alembic_version` was stale at 0006 despite the
   0007/0008 tables existing.** Possible causes: an earlier manual
   table creation outside alembic, or an aborted migration that left
   schema in place but didn't stamp the version row. The DR runbook
   should include a pre-flight check that refuses to start the bot if
   alembic detects pending migrations on a database that's known to
   have production data.
2. **Alembic migrations should be fail-closed on existing tables.**
   The 0007/0008 migrations silently truncated. They should `IF NOT
   EXISTS`-guard, or the bot startup should gate migrations behind
   an explicit env-var rather than auto-run on every boot.
3. **The exporter's monthly drill cold-start guard** was added in
   commit 13 (`BackupVerifyStale`'s `> 0` check). Apply the same
   pattern to `BackupFailed` if/when `kycai_backup_last_success_timestamp`
   is ever seen at 0 in the wild (currently the metric is absent, not
   zero, which Prometheus handles correctly).

### Integration + closure (commits 19-24)

19–22. Integration tests (jobs, backup, obs, DR) — pending from 9B
23. `feat(deploy): docker-compose integration for new services` —
    already landed inline with 9C commit 9 (exporter), so this may
    collapse to a no-op when 9D runs
24. `docs: Phase 9 closure report + operational runbook index`

---

## Next session start

1. Read this file.
2. `git log --oneline 2318645..HEAD` — expect 5 commits on top of 9B
   handoff (`d7479a6`, `47d52ac`, `6514528`, `cebf3f7`, `b7a11eb`).
3. `make test-all` — sanity check, **736 passed, 3 skipped**.
4. Verify live metrics exporter: `curl -sf http://localhost:9201/metrics
   | head -5` — should show `kycai_users_total{plan=...}` lines.
5. Verify Grafana dashboard: `curl -s -u admin:<pw> \
   http://localhost:3000/api/dashboards/uid/phase-9-business | jq
   .dashboard.title` — expect `"KycAI — Phase 9 Business"`.
6. Verify alerts: `curl -s http://localhost:9090/api/v1/rules` — 10
   phase9.* rules, all `health=ok`.
7. Start at commit 14 (`docs(dr): operational runbooks structure`).

---

## Absolute rules reminder (unchanged)

- Never push; never force-push.
- Never touch Phase 7/8 code or schema (9 is purely additive).
- `make test-all` green between every commit.
- `docker compose up -d --force-recreate <service>` (bind-mount inode trap).
- DB: `-U kycai -d kycai` authoritative on `kyc-postgres-1`.
- **New rule after today's incident**: before recreating `telegram-bot`
  or any container that runs Alembic on startup, snapshot critical
  tables (`users`, `user_notes`, `note_chunks`) or confirm a recent
  hourly backup is present. The Phase 9B backup saved us; treat it as
  a mandatory pre-flight rather than a nice-to-have.
