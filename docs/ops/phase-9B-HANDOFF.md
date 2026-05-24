# Phase 9B Handoff — Subphase 9B Complete, Awaiting 9C

**Created:** 2026-04-22  
**Previous session:** Claude Code autonomous Subphase 9B  
**Last SHA:** `337375f` on `master`  
**Base brief:** [`docs/ops/phase-9-autonomous-brief.md`](phase-9-autonomous-brief.md)  
**Previous handoff:** [`docs/ops/phase-9-HANDOFF.md`](phase-9-HANDOFF.md) (Subphase 9A)  
**Status:** Subphase 9B complete. Subphases 9C and 9D pending.

---

## ✅ Subphase 9B — Backup Automation

4 commits, all green on `make test-all`.

| SHA | Commit | Tests delta |
|-----|--------|-------------|
| `6e16751` | feat(backup): Postgres hourly pg_dump script with tiered retention | +0 (shell only) |
| `ae9304f` | feat(backup): vault files daily tarball + offsite sync | +0 (shell only) |
| `615f776` | feat(jobs): register backup scheduler jobs with metrics | +13 |
| `337375f` | feat(backup): restore verification monthly drill | +4 |

Baseline suite: **694 → 711 passed, 3 skipped** (+17 unit tests, 0 failures).
Total running since Phase 9A: **688 → 711**; on-track for the 670-690 end-of-Phase-9 target (already over).

APScheduler job count: **3 → 6** (all persisted in `apscheduler_jobs` table).

---

## What landed

### Shell scripts (new, under `scripts/dr/`)

- **`backup_postgres.sh`** — Custom-format `pg_dump` of the `kycai` DB into
  `$BACKUP_ROOT/postgres/hourly/kycai-<ts>.dump`; `pg_restore --list`
  integrity verification; daily (02:00 UTC) and weekly (Sun 02:00 UTC)
  promotion copies; `find -mmin`/`-mtime` retention (24h hourly / 7d daily
  / 28d weekly); `rsync -az --delete` to Alex2 over Tailscale. Offsite
  failures log a WARN but do not fail the run. All behavior env-configurable.
- **`backup_vault.sh`** — Daily `tar -czf` of `$WORKSPACE_ROOT`, integrity
  via `tar -tzf`, per-day promotion copy, 14d retention, offsite rsync.
- **`backup_verify.sh`** — Monthly drill. Picks latest daily (fallback
  hourly), creates isolated `kycai_verify` DB, restores via `pg_restore`,
  checks `users`/`user_notes` counts against live DB with a 10% drift
  tolerance, drops the temp DB on EXIT trap. Distinct exit codes per
  failure class (2=no backup, 3=restore error, 4=users drift, 5=notes drift).

All three are idempotent, log verbosely to stdout with `[backup_*]` prefixes,
and use `set -euo pipefail`.

### Python scheduler wrapper (new, `src/kycai/jobs/backup.py`)

- `run_postgres_backup()`, `run_vault_backup()`, `run_backup_verify()` —
  async subprocess wrappers that stream stdout into the structured log and
  emit Prometheus metrics.
- `register()` — adds 3 jobs on the global scheduler:
  - `backup_postgres_hourly` — every hour at `:05` UTC
  - `backup_vault_daily` — 02:30 UTC
  - `backup_verify_monthly` — 1st of month at 04:00 UTC

`scheduler.register_all_jobs()` now counts 6.

### New Prometheus metrics

Emitted by `kycai.jobs.backup`:

- `kycai_backup_runs_total{type,status}` — Counter (`type` ∈ `postgres`/`vault`/`verify`; `status` ∈ `ok`/`error`/`missing_script`)
- `kycai_backup_duration_seconds{type}` — Gauge (wall-clock of last success)
- `kycai_backup_size_bytes{type}` — Gauge (last artifact size)
- `kycai_backup_last_success_timestamp{type}` — Gauge (Unix ts)
- `kycai_backup_verify_success` — Gauge (0/1, last drill outcome)
- `kycai_backup_verify_last_run_timestamp` — Gauge (updates on both success and failure)

Subphase 9C will add the Grafana tiles and alert rules that consume them.

---

## Live state (verified after rebuild at `337375f`)

```text
scheduler_started jobs=5          ← restored from apscheduler_jobs table
retention_cleanup_registered      daily 03:00 UTC
orphan_detection_registered       weekly Sun 04:00 UTC
rag_reindex_repair_registered     every 6h at :17 UTC
backup_postgres_registered        hourly :05 UTC
backup_vault_registered           daily 02:30 UTC
backup_verify_registered          monthly 1st 04:00 UTC
jobs_registered count=6
telegram polling started
```

Postgres `apscheduler_jobs`:

```
 id                    | next_run_time (approx)
-----------------------+-----------------------
 backup_postgres_hourly | hourly at :05
 backup_vault_daily     | daily 02:30 UTC
 retention_cleanup      | daily 03:00 UTC
 rag_reindex_repair     | every 6h at :17 UTC
 orphan_detection       | Sun 04:00 UTC
 backup_verify_monthly  | 1st of month 04:00 UTC
```

---

## Smoke-test evidence

| Step | Result |
|------|--------|
| `backup_postgres.sh` manual | 1.26 MB custom dump, `pg_restore --list` OK, rsync to Alex2 OK in <1s |
| `backup_vault.sh` manual | 1.9 kB tarball (17 entries), `tar -tzf` OK, rsync to Alex2 OK |
| `backup_verify.sh` manual | Fresh `kycai_verify` DB created, restored, users=2/2, user_notes=12/12, temp DB dropped via trap |
| Rebuild + recreate | `jobs_registered count=6`, no errors, bot polling resumes |

Artifacts:
- Alex1: `/opt/kyc/logs/backups/postgres/hourly/kycai-20260422-001514.dump`
- Alex2: `alex2:/data/kyc/backups/kycai/postgres/hourly/`

---

## ⚠️ Known limitations / deviations from brief

1. **Backup path differs from brief.** Brief specified `/opt/kyc/backups/` on
   Alex1 and `/opt/backups/kycai/` on Alex2 — both are `root:root`. Used
   `/opt/kyc/logs/backups/` (alex1-owned) and `alex2:/data/kyc/backups/kycai/`
   (alex2-owned) instead. All paths are env-configurable
   (`BACKUP_ROOT`, `OFFSITE_HOST`, `OFFSITE_DIR`). To migrate to the
   brief-specified paths, `sudo chown alex1:alex1 /opt/kyc/backups` and
   `ssh alex2 'sudo mkdir -p /opt/backups/kycai && sudo chown alex2:alex2 /opt/backups/kycai'`,
   then override the env vars or update the script defaults.

2. **`/data` partition on Alex2 is 74% full** (115 GB free). Backups are
   small right now (1-2 MB) so this is fine, but a 9C dashboard tile on
   `/data` free-space would be prudent before vault grows.

3. **APScheduler runs the backup scripts in-process.** The brief suggested
   "system cron for shell scripts, APScheduler only for restore verify."
   We deviated because:
   - APScheduler was already wired up from 9A
   - The subprocess is isolated and the wrapper emits duration/size metrics
   - Adding a separate cron path doubles the failure modes (which one fired?)
   If SRE preference later shifts to cron, the switch is a one-line
   `scheduler.remove_job(JOB_ID_POSTGRES)` + crontab entry — the shell
   scripts stay unchanged.

4. **No DB integration tests added for scheduled backup jobs.**
   `run_postgres_backup` / `run_vault_backup` are exercised against stand-in
   shell scripts in unit tests; the real scripts were exercised manually
   (smoke above). 9B Integration commit (brief commit 20) is deferred to the
   9C/closure session — it needs to orchestrate a disposable Postgres
   container and that's bigger than fits in remaining budget.

---

## 📋 Remaining work (9C/9D, ~10-15 commits)

### Subphase 9C — monitoring depth (commits 9-13)
9. `feat(obs): business metrics exporter service` (new Docker container on :9201)
10. `feat(obs): router performance metrics enrichment`
11. `feat(obs): RAG quality metrics`
12. `feat(obs): Grafana business dashboard` (add backup + job tiles here)
13. `feat(alerts): Phase 9 operational alerts`

**Gotchas for 9C:**
- The new metrics exporter needs entries in `docker-compose.yml` and the
  Prometheus scrape config. Prometheus is up at :9090 (verified).
- Alertmanager already routes to Telegram (Session B closure). Route new
  alerts to the same receiver.
- Phase 9B already emits most of the backup metrics — 9C just needs to
  render tiles and add rules like:
  - `BackupStale`: `time() - kycai_backup_last_success_timestamp{type="postgres"} > 7200`
  - `BackupVerifyFailed`: `kycai_backup_verify_success == 0 and time() - kycai_backup_verify_last_run_timestamp < 86400*35`
  - `RetentionJobStalled`: `rate(kycai_vault_retention_cleanup_runs_total[48h]) == 0`
  - `JobStoreDivergence`: `count(up{job="telegram-bot"}) == 1 and absent(kycai_backup_runs_total)` (scheduler died silently)

### Subphase 9D — disaster recovery (commits 14-18)
14. `docs(dr): operational runbooks structure`
15. `docs(dr): db-restore runbook with verification`
16. `docs(dr): db-corruption, vault-corruption, full-alex1-loss runbooks`
17. `feat(dr): quarterly drill automation`
18. `docs(dr): rto-rpo.md + incident template`

### Integration + closure (commits 19-24)
19-22. Integration tests (jobs, backup, obs, dr)
23. `feat(deploy): docker-compose integration for new services`
24. `docs: Phase 9 closure report + operational runbook index`

---

## Next session start

1. Read this file.
2. `git log --oneline 53c0394..HEAD` — expect 4 commits on top of 9A handoff.
3. `make test-all` — sanity check, 711 passed, 3 skipped.
4. Verify 6 jobs live in `apscheduler_jobs` per the table above.
5. Verify backup artifact exists: `ls /opt/kyc/logs/backups/postgres/hourly/` — should have at least one file from the top-of-hour scheduled run by the time you resume.
6. Resume at commit 9 (`feat(obs): business metrics exporter service`).

## Absolute rules reminder (unchanged)

- Never push; never force-push.
- Never touch Phase 7/8 code or schema (9 is purely additive).
- `make test-all` green between every commit.
- `docker compose up -d --force-recreate <service>` (bind-mount inode trap).
- DB: `-U kycai -d kycai` authoritative on `kyc-postgres-1`.
