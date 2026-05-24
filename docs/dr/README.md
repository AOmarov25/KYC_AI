# Disaster Recovery — KycAI

Operational runbooks for recovering from failures. Every runbook is
version-controlled alongside the code it covers so recovery instructions
stay honest against the live stack.

> **When something is on fire**: find the matching trigger in the table
> below, open the runbook, work top-to-bottom. The order of sections is
> the order you execute them under pressure.

---

## Quick reference — who to page, what to grab

- **Operator**: solo founder (see [contacts.md](contacts.md))
- **On-call dashboards**: Grafana `/d/phase-9-business`, `/d/ops-overview`
- **Alerts**: Prometheus → Alertmanager → Telegram private channel
- **Backups**: `/opt/kyc/logs/backups/postgres/` on Alex1, `/data/kyc/backups/kycai/` on Alex2
- **DB access**: `docker exec -it kyc-postgres-1 psql -U kycai -d kycai`

---

## Runbook index

Ordered by expected frequency — most probable incidents first.

| Trigger | Runbook | RTO | RPO |
|---|---|---|---|
| Bot container crash-looping | [bot-crash-loop.md](runbooks/bot-crash-loop.md) | <5 min | 0 |
| Alembic silently truncated a table | [silent-truncate-alembic.md](runbooks/silent-truncate-alembic.md) | ~2 min | ≤1h |
| Postgres data loss / corruption (general) | [db-restore.md](runbooks/db-restore.md) | ~2 min | ≤1h |
| Postgres disk / bit-level corruption | [db-corruption.md](runbooks/db-corruption.md) | ~15 min | ≤1h |
| Vault workspace files missing / corrupted | [vault-corruption.md](runbooks/vault-corruption.md) | ~10 min | ≤24h |
| Alex1 unavailable (complete loss) | [full-alex1-loss.md](runbooks/full-alex1-loss.md) | 1–4 h | ≤1h |

See also:
- [rto-rpo.md](rto-rpo.md) — Recovery Time / Point objectives per class of incident.
- [incidents/](incidents/) — post-mortem archive with lessons learned.
- [contacts.md](contacts.md) — escalation + vendor contacts.

---

## Runbook format

Every runbook follows the same seven-section template — the sections map
to the stages of incident response, read top-to-bottom under stress:

1. **Trigger** — which alert fires, or the symptom you noticed.
2. **Detection signals** — specific log lines, metric thresholds, or
   query outputs that confirm the hypothesis.
3. **Immediate containment** — stop the bleeding. What to pause / isolate
   so the incident stops getting worse.
4. **Recovery procedure** — numbered steps with exact commands. Copy-
   paste should work; no pseudo-code.
5. **Verification** — how to know recovery actually worked, not just
   "no new errors in last 30 seconds".
6. **Post-incident action items** — the follow-ups that prevent a
   repeat. Create a file in `incidents/` with RCA.
7. **RTO / RPO achieved** — backfilled after a real use. Over time this
   becomes the honest record of what our recovery actually takes.

---

## Drill schedule

- **Monthly** (APScheduler, 1st of month 04:00 UTC): automated Postgres
  restore verification. Reads latest backup, restores to isolated DB,
  runs sanity queries, emits `kycai_backup_verify_success` gauge.
- **Monthly** (APScheduler, 1st of month 04:30 UTC): full DR drill via
  `scripts/dr_drill.sh`. Covers restore + integrity + cleanup; emits
  `kycai_dr_drill_last_success_timestamp{drill_type}` per scenario.
- **Quarterly** (manual): simulate `bot-crash-loop` by killing the bot
  container; confirm auto-recovery within 60 s and no data loss.

Drill failures page via the `BackupVerifyStale` and `DRDrillStale`
Prometheus alerts (see `prometheus/rules/phase_9_ops.yml`).

---

## Pre-deployment safety rules

Phase 9C uncovered a silent-truncate-on-alembic-migration class of bug.
These rules are mandatory before any container recreate that runs
migrations on startup:

1. **Run `scripts/alembic_sanity.sh` before recreate.** Fails closed if
   the database version diverges from the expected head, or if tables
   exist whose `alembic_version` row would trigger a `create_table`.
2. **Run `scripts/pre_rebuild_snapshot.sh` before recreate.** Takes a
   full `pg_dump` tagged with the commit SHA being deployed. This is
   the proven safety net that rescued us in the 9C incident.
3. **Verify the backup with `pg_restore --list`** before recreating the
   container — a corrupt backup is worse than no backup.

See [runbooks/silent-truncate-alembic.md](runbooks/silent-truncate-alembic.md)
for the full story and the deployment runbook for the integrated flow.
