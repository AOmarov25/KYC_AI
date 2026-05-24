# Runbook: Postgres Corruption (general)

Physical or logical corruption of the Postgres data files — bad block,
filesystem failure, WAL corruption, pg_control damage. Distinct from
the application-level silent-truncate scenario (see
[silent-truncate-alembic.md](silent-truncate-alembic.md)) where the
DB itself is healthy but data is wrong.

---

## 1. Trigger

- Alert: `PostgresDown`, `PostgresExporterScrapeFailing`.
- Postgres logs contain any of:
  - `invalid page in block`
  - `could not read block`
  - `data checksum failure`
  - `database files are incompatible with server`
  - `missing WAL segment`
- `docker exec kyc-postgres-1 pg_isready` returns error.

## 2. Detection signals

```bash
# Is Postgres even running?
docker ps --filter name=kyc-postgres-1 --format '{{.Status}}'

# Container logs — look for the red strings
docker logs kyc-postgres-1 --since 30m 2>&1 | \
    grep -iE "invalid page|checksum|corrupt|missing WAL|pg_control"

# Filesystem health (Alex1 hosts /var/lib/docker/volumes)
df -h /var/lib/docker
dmesg -T 2>&1 | tail -50 | grep -iE "ata|sata|nvme|ext4|error|i/o"

# If Postgres will start, try amcheck on a critical index
docker exec kyc-postgres-1 psql -U kycai -d kycai -c \
    "CREATE EXTENSION IF NOT EXISTS amcheck;" 2>/dev/null
docker exec kyc-postgres-1 psql -U kycai -d kycai -c \
    "SELECT bt_index_check('users_pkey');"
```

## 3. Immediate containment

```bash
# Stop writers first — some corruption is made worse by new writes
docker compose stop telegram-bot litellm-proxy

# If Postgres is crash-looping, don't let the restart policy hide the
# underlying damage
docker compose stop postgres

# Snapshot the raw volume before any recovery attempts — this is your
# forensic image in case the first recovery fails
mkdir -p /opt/kyc/logs/forensics/$(date -u +%Y%m%d-%H%M%S)
# Example: copy the whole volume out (stop postgres first)
docker run --rm -v kyc_pg_data:/data \
    -v /opt/kyc/logs/forensics:/out \
    alpine tar czf /out/pg_data-$(date -u +%Y%m%d-%H%M%S).tar.gz -C /data .
```

## 4. Recovery procedure

Recovery strategy depends on severity:

### Path A — Postgres starts, bad block in one table / index

1. Try to `REINDEX` the offending index:
   ```bash
   docker exec kyc-postgres-1 psql -U kycai -d kycai -c \
       "REINDEX INDEX CONCURRENTLY users_pkey;"
   ```
2. If `REINDEX` fails, dump-and-reload the damaged table:
   ```bash
   docker exec kyc-postgres-1 pg_dump -U kycai -d kycai \
       -t users -Fc -f /tmp/users.dump
   docker exec kyc-postgres-1 psql -U kycai -d kycai -c \
       "TRUNCATE users CASCADE;"   # ⚠ blast radius — confirm first
   docker exec kyc-postgres-1 pg_restore --data-only \
       -U kycai -d kycai /tmp/users.dump
   ```

### Path B — Postgres won't start (WAL / pg_control corrupt)

Do **not** attempt `pg_resetwal` as a first step — it loses data
silently. Restore from the most recent backup instead, per
[db-restore.md](db-restore.md) **Mode B (full database swap)**.

Steps:

```bash
# 1. Snapshot the broken volume (if not already done above)
# 2. Bring Postgres up with a fresh volume
docker compose down postgres
docker volume create kyc_pg_data_recovery
# Edit docker-compose override or move the broken volume aside, then:
docker compose up -d postgres
docker exec kyc-postgres-1 pg_isready

# 3. Restore from backup (see db-restore.md Mode B)
bash /opt/kyc/scripts/dr_drill.sh --full-restore \
    --dump /opt/kyc/logs/backups/postgres/daily/$(ls -t /opt/kyc/logs/backups/postgres/daily/ | head -1)
```

### Path C — hardware is suspect

1. Migrate Postgres volume to a different physical disk (Alex1 has
   `/` on LVM, 1.74 TiB; `/data` on dedicated 11 TB).
2. If Alex1 itself is failing, fall through to
   [full-alex1-loss.md](full-alex1-loss.md).

## 5. Verification

```bash
# amcheck on all btree indexes
docker exec kyc-postgres-1 psql -U kycai -d kycai -c \
  "SELECT bt_index_check(indexrelid)
   FROM pg_index
   WHERE indisvalid AND NOT indisunique;"

# Row counts against the backup baseline
docker exec kyc-postgres-1 psql -U kycai -d kycai -c \
  "SELECT 'users' AS tbl, count(*) FROM users
   UNION ALL SELECT 'user_notes', count(*) FROM user_notes
   UNION ALL SELECT 'note_chunks', count(*) FROM note_chunks;"

# Alembic sanity
bash /opt/kyc/scripts/alembic_sanity.sh

# Bring writers back
docker compose up -d telegram-bot litellm-proxy
```

## 6. Post-incident action items

- [ ] File incident under `docs/dr/incidents/YYYY-MM-DD-pg-corruption.md`.
- [ ] If dmesg shows hardware errors, open a ticket with the host
      provider. Do not return to production on a disk that logged an
      I/O error during the incident window.
- [ ] Schedule a `pg_checksums` run on the new volume (enabled by
      default since PG 12, but worth confirming):
      `docker exec kyc-postgres-1 pg_controldata | grep checksum`.
- [ ] Confirm the next scheduled backup succeeded post-recovery.

## 7. RTO / RPO achieved

| Date | Path | RPO | RTO | Notes |
|---|---|---|---|---|
| — | — | — | — | Not yet exercised in production — drill 2026-Q3 planned |
