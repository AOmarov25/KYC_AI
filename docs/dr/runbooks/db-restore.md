# Runbook: Postgres Restore from Backup

Restore the `kycai` Postgres database from a Phase 9B pg_dump backup.
This is the **proven procedure** used successfully during the Phase 9C
Commit 11 incident (2026-04-22), recovered `users` (2), `user_notes`
(12), and `note_chunks` (4) in ~2 minutes with zero net data loss.

> **Use this runbook for**: silent data loss (rows missing from a table),
> accidental `TRUNCATE`, failed migration that ran `create_table` on a
> populated table. For disk/filesystem corruption see [db-corruption.md](db-corruption.md).

---

## 1. Trigger

- Alert: `PostgresDown`, `DatabaseRowCountDrop`, or Telegram operator alert.
- Symptom: users report missing data, or a monitoring query shows row-
  count delta > 10 % on `users` / `user_notes` / `note_chunks`.
- Also: post-deploy sanity check fails the row-count comparison in
  [silent-truncate-alembic.md](silent-truncate-alembic.md).

## 2. Detection signals

```bash
# Current row counts (authoritative — run first to confirm scope)
docker exec kyc-postgres-1 psql -U kycai -d kycai -c \
  "SELECT 'users' AS tbl, count(*) FROM users
   UNION ALL SELECT 'user_notes', count(*) FROM user_notes
   UNION ALL SELECT 'note_chunks', count(*) FROM note_chunks;"

# Postgres container alive?
docker exec kyc-postgres-1 pg_isready -U kycai -d kycai

# Recent suspicious statements in Postgres logs
docker logs kyc-postgres-1 --since 30m 2>&1 | grep -iE "truncate|drop table|create table"
```

Compare row counts to the baseline in the most recent backup:

```bash
LATEST=$(ls -t /opt/kyc/logs/backups/postgres/hourly/*.dump | head -1)
echo "Most recent backup: $LATEST"
docker cp "$LATEST" kyc-postgres-1:/tmp/sanity.dump
docker exec kyc-postgres-1 pg_restore --list /tmp/sanity.dump | head -5
docker exec kyc-postgres-1 rm /tmp/sanity.dump
```

## 3. Immediate containment

```bash
# Stop all writers so the restore is against a frozen state
docker compose stop telegram-bot litellm-proxy

# Confirm Postgres itself is still running (we restore data, not server)
docker exec kyc-postgres-1 pg_isready -U kycai -d kycai
```

Do **not** stop `kyc-postgres-1` — we need it running to execute the
restore.

## 4. Recovery procedure (proven, from 9C incident)

Choose the appropriate restore mode:

- **Mode A — data-only restore of specific tables** (silent truncate,
  accidental TRUNCATE/DELETE, table schema is intact). This is the
  procedure used on 2026-04-22.
- **Mode B — full database swap** (entire DB is corrupted / wrong
  schema / unusable).

### Mode A — data-only restore (≤ 2 min)

```bash
LATEST=$(ls -t /opt/kyc/logs/backups/postgres/hourly/*.dump | head -1)
echo "Restoring from: $LATEST"

# Copy backup into Postgres container
docker cp "$LATEST" kyc-postgres-1:/tmp/restore.dump

# Verify backup integrity before touching live data
docker exec kyc-postgres-1 pg_restore --list /tmp/restore.dump > /dev/null
echo "Backup verified OK"

# Data-only restore of affected tables — disable triggers so FKs don't
# fire in the wrong order, no-owner so we don't need superuser ident,
# no-privileges so grants aren't reshuffled.
docker exec kyc-postgres-1 pg_restore \
    --data-only --disable-triggers \
    --no-owner --no-privileges \
    -U kycai -d kycai \
    -t users -t user_notes -t note_chunks \
    /tmp/restore.dump

# Clean up
docker exec kyc-postgres-1 rm /tmp/restore.dump
```

### Mode B — full database swap (≤ 10 min)

```bash
LATEST=$(ls -t /opt/kyc/logs/backups/postgres/hourly/*.dump | head -1)
echo "Restoring from: $LATEST"

# Copy backup into Postgres container
docker cp "$LATEST" kyc-postgres-1:/tmp/restore.dump
docker exec kyc-postgres-1 pg_restore --list /tmp/restore.dump > /dev/null

# Fresh DB — kycai user has CREATEDB privilege (not superuser postgres)
docker exec kyc-postgres-1 psql -U kycai -d postgres \
    -c "DROP DATABASE IF EXISTS kycai_restore;"
docker exec kyc-postgres-1 psql -U kycai -d postgres \
    -c "CREATE DATABASE kycai_restore OWNER kycai;"

# Restore into the scratch DB
docker exec kyc-postgres-1 pg_restore \
    --no-owner --no-privileges \
    -U kycai -d kycai_restore \
    /tmp/restore.dump

# Sanity check before swap
docker exec kyc-postgres-1 psql -U kycai -d kycai_restore \
    -c "SELECT count(*) FROM users, user_notes, note_chunks;"

# Swap — brief outage window (< 5 s)
docker exec kyc-postgres-1 psql -U kycai -d postgres \
    -c "ALTER DATABASE kycai RENAME TO kycai_broken;"
docker exec kyc-postgres-1 psql -U kycai -d postgres \
    -c "ALTER DATABASE kycai_restore RENAME TO kycai;"

# Clean up
docker exec kyc-postgres-1 rm /tmp/restore.dump
```

Keep `kycai_broken` for at least 24 h in case forensic analysis is
needed. Drop it with `DROP DATABASE kycai_broken;` after sign-off.

## 5. Verification

```bash
# Row counts match expected baseline
docker exec kyc-postgres-1 psql -U kycai -d kycai -c \
  "SELECT 'users' AS tbl, count(*) FROM users
   UNION ALL SELECT 'user_notes', count(*) FROM user_notes
   UNION ALL SELECT 'note_chunks', count(*) FROM note_chunks;"

# Bring writers back
docker compose up -d telegram-bot litellm-proxy

# Telegram smoke: /start, /note list
# Metrics: exporter publishing non-zero users/notes
curl -sf http://localhost:9201/metrics | grep -E 'kycai_users_total|kycai_vault_notes_active_total'

# No migration drift
docker exec kyc-postgres-1 psql -U kycai -d kycai \
    -c "SELECT version_num FROM alembic_version;"
```

## 6. Post-incident action items

- [ ] Open an incident file in `docs/dr/incidents/` using the template.
- [ ] Identify *why* the loss happened (manual, migration, application
      bug). Fix the root cause — this runbook covers symptoms.
- [ ] If the cause was a migration, run `scripts/alembic_sanity.sh` and
      add guards as needed (see [silent-truncate-alembic.md](silent-truncate-alembic.md)).
- [ ] Backfill `docs/dr/rto-rpo.md` observed-vs-target table with the
      actual RTO / RPO achieved.
- [ ] Confirm the next hourly backup ran successfully after recovery
      (`kycai_backup_last_success_timestamp{type="postgres"}`).

## 7. RTO / RPO achieved

| Date | Mode | RPO | RTO | Notes |
|---|---|---|---|---|
| 2026-04-22 | A (data-only) | ≤ 1 h (00:15 → 00:46) | ~2 min | Phase 9C Commit 11 incident — first production use |
