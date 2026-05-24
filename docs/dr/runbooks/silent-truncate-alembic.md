# Runbook: Alembic Silent Truncate

An Alembic migration's `op.create_table(...)` call runs unconditionally
against a database whose `alembic_version` row is stale but whose
target tables already exist with live data. The migration does **not**
detect the collision — it creates the tables idempotently via side
effects, and in some edge cases leaves them empty after the upgrade.

This runbook covers the **specific** failure mode observed during the
Phase 9C Commit 11 incident on 2026-04-22. See the incident record at
[../incidents/2026-04-22-alembic-silent-truncate.md](../incidents/2026-04-22-alembic-silent-truncate.md)
for the post-mortem.

> **Why we have this runbook**: general DB restore (`db-restore.md`)
> covers *how* to get data back. This runbook covers *why it happened*
> and *how to prevent a repeat* — the piece that a pure restore doesn't
> give you.

---

## 1. Trigger

- You just recreated `kyc-telegram-bot-1` (or any container that runs
  Alembic on startup).
- Shortly after, the dashboard shows `kycai_users_total` / `kycai_vault_notes_active_total`
  drop to or near zero.
- Bot logs contain lines like:
  ```
  INFO  [alembic.runtime.migration] Running upgrade 0006_... -> 0007_user_notes
  INFO  [alembic.runtime.migration] Running upgrade 0007_... -> 0008_note_chunks
  ```
  when the DB *already* had those tables populated.

## 2. Detection signals

```bash
# Did Alembic just run upgrades on boot?
docker logs kyc-telegram-bot-1 --since 10m 2>&1 | \
    grep -E "alembic.runtime.migration|Running upgrade|Running downgrade"

# What version does the DB think it's at now?
docker exec kyc-postgres-1 psql -U kycai -d kycai -c \
    "SELECT version_num FROM alembic_version;"

# Row counts on the suspect tables — compare against your baseline
docker exec kyc-postgres-1 psql -U kycai -d kycai -c \
  "SELECT 'users' AS tbl, count(*) FROM users
   UNION ALL SELECT 'user_notes', count(*) FROM user_notes
   UNION ALL SELECT 'note_chunks', count(*) FROM note_chunks;"

# Metrics-exporter tells the same story
curl -sf http://localhost:9201/metrics | \
    grep -E 'kycai_users_total|kycai_vault_notes_active_total'
```

If row counts are zero or orders-of-magnitude lower than the most recent
`backup_verify_success` baseline, you are in this scenario.

## 3. Immediate containment

```bash
# Stop the writer that just ran the bad migration
docker compose stop telegram-bot

# Leave Postgres + metrics exporter up (restore needs Postgres)
```

Do not `docker compose up` the bot again until recovery is complete —
otherwise it will re-run the same migration path on restart.

## 4. Recovery procedure

The procedure is the **Mode A data-only restore** from [db-restore.md](db-restore.md).
Reproduced here with the exact commands used on 2026-04-22:

```bash
# Pick the most recent hourly backup taken before the truncate
LATEST=$(ls -t /opt/kyc/logs/backups/postgres/hourly/*.dump | head -1)
echo "Restoring from: $LATEST"

docker cp "$LATEST" kyc-postgres-1:/tmp/prephase9c.dump

# Verify backup integrity before touching data
docker exec kyc-postgres-1 pg_restore --list /tmp/prephase9c.dump > /dev/null

# Data-only restore of the three affected tables
docker exec kyc-postgres-1 pg_restore \
    --data-only --disable-triggers \
    --no-owner --no-privileges \
    -U kycai -d kycai \
    -t users -t user_notes -t note_chunks \
    /tmp/prephase9c.dump

docker exec kyc-postgres-1 rm /tmp/prephase9c.dump
```

Before restarting the bot, **fix the migration divergence**:

```bash
# Check what alembic_version says now vs. the migration files on disk
docker exec kyc-postgres-1 psql -U kycai -d kycai -c \
    "SELECT version_num FROM alembic_version;"

ls /opt/kyc/src/kycai/db/alembic/versions/ | sort | tail -3
```

If `version_num` is stale (points at a revision older than the topology
on disk), stamp the head *before* restarting the bot:

```bash
# Only when the schema is already correct — this UPDATE tells Alembic
# "stop trying to upgrade, we're already at the head".
docker exec kyc-postgres-1 psql -U kycai -d kycai -c \
    "UPDATE alembic_version SET version_num = '0008_note_chunks';"
```

Run `scripts/alembic_sanity.sh` (added in Phase 9D Commit 18) to confirm
the DB is at the expected head *and* the tables exist:

```bash
bash /opt/kyc/scripts/alembic_sanity.sh
```

Restart the bot:

```bash
docker compose up -d telegram-bot
docker logs kyc-telegram-bot-1 --since 30s 2>&1 | head -20
```

## 5. Verification

```bash
# Row counts match the backup
docker exec kyc-postgres-1 psql -U kycai -d kycai -c \
  "SELECT 'users' AS tbl, count(*) FROM users
   UNION ALL SELECT 'user_notes', count(*) FROM user_notes
   UNION ALL SELECT 'note_chunks', count(*) FROM note_chunks;"

# No second round of migrations on the restart
docker logs kyc-telegram-bot-1 --since 2m 2>&1 | \
    grep -E "Running upgrade|Running downgrade" || echo "OK: no migration ran"

# Exporter sees the restored users
curl -sf http://localhost:9201/metrics | grep kycai_users_total

# Telegram smoke test: /start, /note list
```

## 6. Post-incident action items

- [ ] File the incident under [`../incidents/`](../incidents/) with
      `YYYY-MM-DD-alembic-silent-truncate.md` naming.
- [ ] Update the 9C incident post-mortem if new lessons emerged.
- [ ] Confirm `scripts/pre_rebuild_snapshot.sh` was used for this
      recreate — if not, that's the primary action item.
- [ ] Guard the affected migration(s) with `IF NOT EXISTS` at the SQL
      level *or* an in-migration check that raises `RuntimeError` when
      the target table already contains rows.
- [ ] Consider disabling auto-run of Alembic on bot startup (move to an
      explicit `make migrate` flow) — see `src/kycai/db/migrations.py`
      and the bot entry point.

## 7. Prevention

Two layers of defence are now in place (all landed in Phase 9D):

1. **Pre-rebuild snapshot** — `scripts/pre_rebuild_snapshot.sh` wraps
   any `docker compose up -d --force-recreate` with an automatic
   pg_dump tagged with the target service. Without this, we had no
   guaranteed snapshot at the moment of the migration.

2. **Alembic sanity check** — `scripts/alembic_sanity.sh` is the
   **mandatory pre-rebuild gate**: compares the current `version_num`
   against the head on disk; refuses to proceed if the DB would run
   `create_table` on a table that already has rows. Also surfaces a
   warning if any migration file in `versions/` is missing from the DB
   history.

Both scripts must run and pass before any container recreate that
triggers Alembic. The deployment runbook (Commit 23) codifies this as
the single entry point.

## 8. RTO / RPO achieved

| Date | RPO | RTO | Notes |
|---|---|---|---|
| 2026-04-22 | ≤ 1 h | ~2 min | First production use of Phase 9B backups; recovery command is now this runbook's §4 |
