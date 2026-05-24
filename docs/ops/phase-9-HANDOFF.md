# Phase 9 Handoff — Subphase 9A Complete, Awaiting 9B/9C/9D

**Created:** 2026-04-21 22:51 UTC  
**Previous session:** Claude Code autonomous Subphase 9A  
**Last SHA:** `6bcd80e` on `master`  
**Base brief:** `/opt/kyc/docs/ops/phase-9-autonomous-brief.md`  
**Status:** Subphase 9A complete. Subphases 9B, 9C, 9D pending.

---

## ✅ What's done — Subphase 9A (Background Workers)

### Commits landed (4 total, 650d5ec → 6bcd80e)

| SHA | Commit | Tests delta |
|---|---|---|
| `650d5ec` | feat(jobs): APScheduler infrastructure + Postgres jobstore | +12 |
| `830a1e3` | feat(jobs): retention cleanup worker for soft-deleted notes | +12 |
| `843ebd5` | feat(jobs): orphan file detection worker | +9 |
| `6bcd80e` | feat(jobs): RAG reindex repair worker | +11 |

**Tests:** 644 → 688 passed, 3 skipped (+44, zero red).

### Files created

- `src/kycai/jobs/__init__.py`
- `src/kycai/jobs/scheduler.py` — `AsyncIOScheduler` + Postgres jobstore
- `src/kycai/jobs/retention_cleanup.py`
- `src/kycai/jobs/orphan_detection.py`
- `src/kycai/jobs/rag_reindex_repair.py`
- `src/kycai/obs/metrics.py` — 8 new Prometheus counters/gauges

### Files modified

- `config/plans.py` — added `vault.retention_days` (30 default / 90 Enterprise) + `get_vault_retention_days()` helper
- Bot main entry — `start_scheduler()` + `register_all_jobs()` on startup, `shutdown_scheduler()` on shutdown
- `apscheduler_jobs` table — auto-created by APScheduler on first run (jobstore schema)

### 3 jobs registered

| Job ID | Schedule (UTC) | Purpose |
|---|---|---|
| `retention_cleanup` | Daily 03:00 | Hard-delete soft-deleted notes past retention SLA |
| `orphan_detection` | Sunday 04:00 (weekly) | Scan vaults for files without DB row |
| `rag_reindex_repair` | Every 6h on :17 | Find chunks with NULL embedding, retry indexing |

### Snapshot taken

```
/opt/kyc/logs/phase-9-backups/pre-phase9-20260421-225140.dump
```

Use this for rollback if 9B/9C/9D introduce regressions.

---

## 🔴 CRITICAL — APScheduler not yet running in production

The code is committed but the bot container still runs pre-Phase-9A image. Until rebuild, **scheduler is dormant and jobs never fire**.

### Required before Subphase 9B starts

```bash
cd /opt/kyc
docker compose build telegram-bot
docker compose up -d --force-recreate telegram-bot
sleep 15
docker logs kyc-telegram-bot-1 2>&1 | grep -iE "scheduler|jobs_registered"
```

**Expected output:**
```
scheduler_started jobs=0
jobs_registered count=3
```

### Verify scheduler persistence in Postgres

```bash
docker exec kyc-postgres-1 psql -U kycai -d kycai -c "
SELECT id, next_run_time 
FROM apscheduler_jobs 
ORDER BY next_run_time;
"
```

**Expected:** 3 rows — `retention_cleanup`, `orphan_detection`, `rag_reindex_repair` with future `next_run_time`.

If 0 rows or scheduler errors in logs → **STOP, debug startup integration before 9B**.

---

## ⚠️ Known bug found in Phase 8C smoke test (fix recommended before 9B)

### Bug: `slugify()` fails on Cyrillic-only titles

**Location:** `src/kycai/vault/paths.py:56`

**Behavior:**
- Input "План на завтра" → `SLUG_PATTERN.sub('-', ...)` collapses all Cyrillic to `-`
- After `strip('-')` → empty string → raises `VaultPathError`

**Observed impact:** During Phase 8C smoke test, LLM tool-calling failed 2× for Russian titles before falling back to English.

**Metrics captured:**
```
vault_create_note{status=created, tier=pro}              = 1
vault_create_note{status=error:internal_error, tier=pro} = 2   ← Cyrillic slug fail
vault_get_note{status=ok, tier=pro}                      = 1
vault_search{status=ok, tier=pro}                        = 2
```

### Recommended fix (2 commits, ~20 min)

1. Add `transliterate` package (Russian → Latin)
2. Fall back to `note-{YYYYMMDD-HHMMSS}` if transliteration produces empty string
3. Never raise on non-empty input

Claude Code session for this is documented in Phase 9 handoff companion (see Action 2 in chat).

**Suggested sequence:** Fix slug bug BEFORE starting 9B. Runs in parallel scope, independent of Phase 9 work, but unblocks comfortable Russian UX.

---

## 📋 What's pending — Subphases 9B, 9C, 9D

### Subphase 9B — Backup automation (commits 5-8)

Brief section: `phase-9-autonomous-brief.md` §SUBPHASE 9B.

Next commit to start: **Commit 5 — `feat(backup): Postgres hourly pg_dump script`**

Commits planned:
5. feat(backup): Postgres hourly pg_dump script
6. feat(backup): vault files daily tarball  
7. feat(jobs): backup scheduler jobs
8. feat(backup): restore verification monthly drill

**Estimated:** 2-3 hours, ~4-6 commits (including buffer for fixes).

### Subphase 9C — Monitoring depth (commits 9-13)

Brief section: `phase-9-autonomous-brief.md` §SUBPHASE 9C.

Commits planned:
9. feat(obs): business metrics exporter service
10. feat(obs): router performance metrics enrichment
11. feat(obs): RAG quality metrics
12. feat(obs): Grafana business dashboard
13. feat(alerts): Phase 9 operational alerts

**Estimated:** 3-4 hours, ~5-7 commits.

### Subphase 9D — Disaster Recovery (commits 14-18)

Brief section: `phase-9-autonomous-brief.md` §SUBPHASE 9D.

Commits planned:
14. docs(dr): operational runbooks structure
15. docs(dr): db-restore runbook with verification
16. docs(dr): db-corruption + vault-corruption + full-alex1-loss runbooks
17. feat(dr): quarterly drill automation
18. docs(dr): rto-rpo.md + incident template

**Estimated:** 2-3 hours, ~5-7 commits (mostly docs).

### Integration + closure (commits 19-24)

19. test(jobs): integration tests for scheduler + all jobs
20. test(backup): integration tests for backup scripts
21. test(obs): metrics exporter tests
22. test(dr): drill automation tests
23. feat(deploy): docker-compose integration for new services
24. docs: Phase 9 closure report + operational runbook index

Commits 25-30: buffer for fixes, iteration, unforeseen issues.

---

## 🎯 Recommended execution sequence

### Option A (conservative, recommended)

```
1. Rebuild bot + verify Phase 9A scheduler live in production (5 min)
2. Slug fix autopilot (~20 min, 2 commits)
3. Subphase 9B autopilot (~2-3h, 4-6 commits)
4. STOP — handoff for Subphase 9C
5. Tomorrow: Subphase 9C autopilot (~3-4h)
6. Day after: Subphase 9D + integration + closure
```

### Option B (aggressive)

```
1. Rebuild bot (5 min)
2. Skip slug fix (defer to Phase 10)
3. Subphase 9B + 9C + 9D + closure in one autopilot (~8-10h, 22+ commits)
```

**Risk of Option B:** Context budget exhaustion mid-9C or mid-9D → partial broken state.

---

## 🛡️ Absolute invariants (preserved from Phase 9 brief)

- NEVER push to remote
- NEVER force-push
- NEVER touch Phase 7/8 code or schema (Phase 9 is purely additive)
- NEVER run destructive SQL without explicit confirmation
- NEVER skip `make test-all` between commits
- Backup scripts MUST be idempotent
- Jobs MUST handle failures gracefully (log + continue, never crash scheduler)
- DB authoritative: `-U kycai -d kycai` on `kyc-postgres-1`
- Single-tenant Postgres (NO separate litellm db)
- Use `docker compose up -d --force-recreate` for container restarts (bind-mount inode trap)

---

## 📊 Production state snapshot at handoff

- **HEAD:** `6bcd80e` on `master`
- **Tests:** 688 passed, 3 skipped
- **Phase 7 services:** All healthy (Alex1 + Alex2)
- **Phase 8A (CRUD):** Live, user-validated
- **Phase 8B (RAG):** Live, P95 41ms, user-validated
- **Phase 8C (LLM tools):** Live, 4 smoke tests passed, Prometheus counters incrementing
- **Phase 9A (scheduler code):** Committed but NOT YET RUNNING — rebuild pending
- **Backups:** None automated yet (9B pending)
- **Monitoring depth:** Infrastructure metrics only, no business metrics yet (9C pending)
- **DR docs:** None yet (9D pending)

---

## 🚀 Next session start point

**For Subphase 9B:**

```
Read /opt/kyc/docs/ops/phase-9-autonomous-brief.md
Read /opt/kyc/logs/phase-9-HANDOFF.md

Execute Subphase 9B starting from Commit 5 (feat(backup): Postgres hourly pg_dump script).
Pre-flight requires Phase 9A scheduler verified running in production.
Stop at natural boundary after Subphase 9B complete, write handoff for 9C.
```

Detailed Subphase 9B promt lives in chat with user — retrieve from there when resuming.
