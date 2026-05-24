# Incident: Alembic Silent Truncate During Phase 9C Commit 11

## Summary

Recreating `kyc-telegram-bot-1` during Phase 9C Commit 11 triggered
Alembic migrations `0007_user_notes` and `0008_note_chunks` against a
database whose `alembic_version` row was stale at `0006` even though
the target tables already existed with live data. The `op.create_table`
calls executed against the populated tables and left them empty,
clearing `users` (2 → 0), `user_notes` (12 → 0), and `note_chunks`
(4 → 0). Recovered in ~2 minutes using the Phase 9B hourly backup
captured at 00:15:14 UTC via `pg_restore --data-only
--disable-triggers`. First production use of the Phase 9B backup
infrastructure — saved the Phase 9C work.

- **Detected**: 2026-04-22 00:46 UTC (operator, via metrics drop)
- **Resolved**: 2026-04-22 00:48 UTC
- **Duration**: ~2 minutes of data loss; service never went fully down
- **Severity**: SEV-2 (data loss, limited blast radius — two users)
- **Scope**: `users`, `user_notes`, `note_chunks` tables in the
  `kycai` database. Downstream effect on the metrics exporter
  (`kycai_users_total` briefly reported 0) and any in-flight RAG
  search, which would have returned empty.

## Timeline

All times UTC.

| Time | Actor | Event |
|---|---|---|
| 00:15:14 | cron | Phase 9B hourly backup captured the pre-incident state |
| 00:35 | operator | Started Phase 9C Commit 11 work (RAG quality metrics) |
| 00:46 | operator | `docker compose up -d --force-recreate telegram-bot` |
| 00:46 | bot | Alembic ran `0006 → 0007 → 0008` upgrades; `create_table` calls executed against already-populated tables |
| 00:46 | operator | Metrics-exporter scrape returns `kycai_users_total = 0`; query confirms DB row counts collapsed to 0 |
| 00:47 | operator | `docker compose stop telegram-bot` |
| 00:47 | operator | `pg_restore --data-only --disable-triggers --no-owner --no-privileges -U kycai -d kycai -t users -t user_notes -t note_chunks /tmp/prephase9c.dump` |
| 00:48 | operator | Row counts verified: `users=2 user_notes=12 note_chunks=4` |
| 00:49 | operator | `docker compose up -d telegram-bot` (re-migration did not re-run; schema was already at head) |
| 00:50 | operator | Telegram smoke test OK; exporter back to expected numbers |

## Impact

- **Users**: 2 affected (full test cohort at time of incident — no
  external / paying users yet).
- **Data**: 12 notes + 4 RAG chunks temporarily missing for ~2 minutes;
  all restored from the 00:15 hourly backup with no net loss (no
  writes landed between the backup and the truncate for the affected
  tables).
- **Availability**: bot was stopped ~1 minute for restore.
- **Metrics**: RPO achieved ≤ 1 h (target ≤ 1 h — met); RTO achieved
  ~2 min (target ≤ 10 min — exceeded).

## Root cause

- **Trigger**: `docker compose up -d --force-recreate telegram-bot`
  during Phase 9C work.
- **Contributing cause**: the bot's startup path runs Alembic
  unconditionally, and `alembic_version` was stale at `0006` while the
  tables that `0007` / `0008` create already existed with rows.
- **Root cause**: the migrations use bare `op.create_table(...)` with
  no `IF NOT EXISTS` guard and no pre-flight check for row count on
  the target tables. Nothing stood between a stale `alembic_version`
  row and silent data loss.

Why `alembic_version` was at `0006` when the downstream tables already
existed remains unclear. The most likely explanation: an earlier manual
schema creation (during Phase 8A development) populated the tables
without stamping alembic, leaving the divergence dormant until a
container recreate triggered Alembic's upgrade path.

## Detection

Detected by the operator observing `kycai_users_total` drop to 0 in
the metrics-exporter output seconds after the bot recreate. No alert
fired — `UserGrowthAnomaly` fires on `delta[1h] > 50`, which did not
match a two-user collapse. This is the correct behaviour for the
alert (we don't want to page on normal user-count wobble), but it
underlines the importance of the operator being eyes-on during
deployments.

Monitoring gap: we have metrics on user count, but no direct metric on
*row-count deltas* that would have fired sharply here. Adding such a
metric for every critical table is heavy-handed; instead, the
remediation is prevention (pre-rebuild snapshot + alembic sanity
check), not more alerts.

## Response

What worked:

- The Phase 9B hourly backup existed, was readable, and was at an
  obvious path (`/opt/kyc/logs/backups/postgres/hourly/`).
- `pg_restore --data-only --disable-triggers` was the exact right
  shape — the schema was fine, only rows needed to come back.
- `kyc-postgres-1` was up throughout, so restore was a docker cp +
  pg_restore against a live server, no restart needed.

What slowed us down:

- The db-restore runbook did not exist yet. The operator constructed
  the pg_restore command from first principles; a runbook would have
  saved ~30 seconds and, more importantly, removed the risk of
  picking the wrong flags under pressure. The runbook now exists
  (Phase 9D Commit 15) and encodes the exact working command.

## What went well

- Phase 9B's hourly backup cadence (1 h RPO) matched the RPO budget
  of this incident exactly.
- The metrics exporter was running and visible, so the data loss was
  observable within seconds rather than hours.
- Container recreate did not disturb Postgres itself — the data
  survived on disk and was recoverable via pg_restore rather than a
  full volume restore.

## What went poorly

- Auto-run Alembic on bot boot is a footgun: recreating a container
  for an unrelated reason can silently mutate the schema. Deployment
  should require an explicit operator decision to run migrations.
- No pre-rebuild snapshot. If the hourly backup had been rotated out
  or corrupt, we'd have fallen back to daily (≤ 24 h RPO) instead of
  ≤ 1 h.
- No alembic sanity gate. A trivial script could have refused to
  start the bot with the divergence we had, and it didn't exist.

## Action items

| # | Action | Owner | Due | Status |
|---|---|---|---|---|
| 1 | Add `scripts/alembic_sanity.sh` as pre-rebuild gate (refuses to start if version diverges / tables would be silently recreated) | founder | 2026-04-22 | closed (Phase 9D Commit 18) |
| 2 | Add `scripts/pre_rebuild_snapshot.sh` wrapper around `docker compose up -d --force-recreate` | founder | 2026-04-22 | closed (Phase 9D Commit 18) |
| 3 | Document in CLAUDE.md / deployment runbook that both scripts are mandatory pre-rebuild | founder | 2026-04-23 | open — lands in Phase 9D Commit 23 |
| 4 | Guard `0007_user_notes` and `0008_note_chunks` with `IF NOT EXISTS` or fail-closed row-count check | founder | 2026-05-15 | open |
| 5 | Consider moving Alembic out of bot startup into an explicit `make migrate` step | founder | 2026-05-15 | open |

## Related

- Runbook used (ad hoc, now canonical): [../runbooks/db-restore.md](../runbooks/db-restore.md)
- New runbook written from this incident: [../runbooks/silent-truncate-alembic.md](../runbooks/silent-truncate-alembic.md)
- Related incidents: none (first production incident post-Phase-9B)
- Upstream commits: `9d94ab4` (Phase 9C handoff, documents the incident)
