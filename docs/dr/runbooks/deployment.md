# Runbook: Deployment (container recreate)

Mandatory flow for any `docker compose up -d --force-recreate` that
hits a container which runs Alembic on startup. The bot is the primary
candidate; other services don't run Alembic but this flow is harmless
against them, so when in doubt, use it.

Born from the Phase 9C Commit 11 incident (see
[../incidents/2026-04-22-alembic-silent-truncate.md](../incidents/2026-04-22-alembic-silent-truncate.md)).

---

## 1. Trigger

Any of:

- Code change lands on master and needs to roll out to the bot.
- Config change to `litellm-config.yaml`, env vars in `.env`, or a bind
  mount needs to take effect.
- Bot is wedged and you want to recycle it.

## 2. Pre-flight

```bash
# Sanity: git clean, on the intended branch / SHA
cd /opt/kyc
git status --porcelain        # should be empty
git log -1 --oneline

# Disk: enough space for the snapshot (< 5 MB today, but grows)
df -h /opt
```

## 3. The deployment flow

There is exactly one approved entry point:

```bash
cd /opt/kyc
bash scripts/pre_rebuild_snapshot.sh <service>...
```

For example:

```bash
# Common case: recreate the bot only
bash scripts/pre_rebuild_snapshot.sh telegram-bot

# Multi-service recreate (order matters — see below)
bash scripts/pre_rebuild_snapshot.sh telegram-bot litellm-proxy
```

This wrapper does four things, in order:

1. **Runs `scripts/alembic_sanity.sh`** — hard gate. Refuses to proceed
   if the DB's `alembic_version` row diverges from the head on disk
   *and* a pending migration would run `create_table` against a
   populated table. This is the check that would have blocked the
   9C silent-truncate incident.

2. **Takes a tagged `pg_dump`** into
   `logs/backups/postgres/pre-rebuild/` with filename
   `kycai-pre-rebuild-<UTC-TIMESTAMP>-<SHORT-SHA>.dump`. This gives
   you a known-good restore point tagged with the exact commit being
   deployed.

3. **Verifies the dump** via `pg_restore --list`. Aborts on a corrupt
   dump.

4. **Recreates the named services** via `docker compose up -d
   --force-recreate <services>`.

If any step fails the wrapper exits non-zero and the services are not
touched.

## 4. Post-deploy verification

```bash
# Containers healthy
docker compose ps | grep -v "Up"   # expect empty

# Alembic didn't migrate against live data
docker exec kyc-postgres-1 psql -U kycai -d kycai -c \
    "SELECT version_num FROM alembic_version;"

# Row counts match pre-deploy (for the bot recreate specifically)
docker exec kyc-postgres-1 psql -U kycai -d kycai -c \
  "SELECT 'users' AS tbl, count(*) FROM users
   UNION ALL SELECT 'user_notes', count(*) FROM user_notes
   UNION ALL SELECT 'note_chunks', count(*) FROM note_chunks;"

# Scheduler started with all 7 jobs (Phase 9A + 9B + 9D)
docker logs kyc-telegram-bot-1 --since 2m 2>&1 | \
    grep -E "jobs_registered|scheduler_started"
# Expected: `{"count": 7, "event": "jobs_registered"}`

# Metrics exporter still up
curl -sf http://localhost:9201/metrics | head -3

# Telegram smoke — /start, /note list, /ask
```

## 5. When it goes wrong

If `alembic_sanity.sh` fails with exit code 4 (populated target table +
pending migration):

1. Stop. **Do not bypass with `SKIP_SANITY=1`**.
2. Investigate why alembic is out of sync:
   ```bash
   docker exec kyc-postgres-1 psql -U kycai -d kycai -c \
       "SELECT version_num FROM alembic_version;"
   ls /opt/kyc/src/kycai/db/alembic/versions/ | sort | tail -3
   ```
3. If the schema on disk matches the "head" revision (the tables are
   already the way they should be), *stamp* the DB and re-run:
   ```bash
   docker exec kyc-postgres-1 psql -U kycai -d kycai -c \
       "UPDATE alembic_version SET version_num = '<head_revision>';"
   bash scripts/pre_rebuild_snapshot.sh telegram-bot
   ```
4. If the schema does *not* match and migrations genuinely need to
   run: take a manual snapshot, run migrations via
   `docker exec kyc-telegram-bot-1 alembic upgrade head`, then verify
   row counts haven't collapsed.

## 6. Post-incident action items

- [ ] Every deployment adds a line to the relevant CHANGELOG / release
      note with the pre-rebuild snapshot filename so the trail is
      auditable.
- [ ] If the sanity gate fails, file an entry under `docs/dr/incidents/`
      even if no data was lost — the "near miss" is worth the record.

## 7. Observed deploys

Backfilled after each real use.

| Date | Service(s) | Snapshot SHA | Notes |
|---|---|---|---|
| 2026-04-22 | telegram-bot | pre-rebuild-20260422-011853-35278e1 | Dry-run verification during Phase 9D Commit 18 |
| 2026-04-22 | telegram-bot | pre-rebuild-20260422-013155-5873b22 | Phase 9D Commit 23 — activated `dr_drill_monthly` job (jobs_registered=7) |

---

## 8. Offsite sync installation (Phase 9B hotfix round 2)

Round 2 moved the offsite rsync out of the bot container (which has no
SSH binary) and into a host-level systemd timer that runs every 15
minutes. The units + script land in the repo; the operator installs
them once with sudo.

### Install on Alex1

```bash
sudo cp /opt/kyc/deployment/systemd/kycai-offsite-sync.service /etc/systemd/system/
sudo cp /opt/kyc/deployment/systemd/kycai-offsite-sync.timer   /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now kycai-offsite-sync.timer
```

The unit runs as `alex1:alex1` and uses the host user's existing SSH
identity to reach `alex2` over Tailscale. No extra key rotation is
required if `ssh alex2` already works without a password.

### Verify

```bash
# Timer is scheduled
systemctl list-timers | grep kycai-offsite-sync

# First run succeeded
systemctl status kycai-offsite-sync.service
journalctl -u kycai-offsite-sync.service --since "30 min ago"

# Latest backup mirrored to Alex2
ssh alex2 'ls -lt /data/kyc/backups/kycai/postgres/hourly/ | head -3'

# Prometheus textfile-collector metric emitted
cat /var/lib/node_exporter/textfile_collector/kycai_offsite_sync.prom 2>/dev/null \
    || cat /opt/kyc/logs/metrics/kycai_offsite_sync.prom
```

### Troubleshooting

- **Authentication failed** — run `ssh -v alex2` from the `alex1` shell
  to confirm the identity. If the timer user is different, adjust
  `User=` / `Group=` in the service unit or use an agent socket.
- **Timer not firing** — `systemctl status kycai-offsite-sync.timer`
  and look at `Next:` / `Last:` timestamps.
- **Rsync hangs** — the script's `--timeout=120` bounds each attempt at
  2 minutes; check `tailscale status` for link health and `journalctl
  -u kycai-offsite-sync.service` for the rsync output.
- **Metric absent** — the script prefers
  `/var/lib/node_exporter/textfile_collector/` (writable by `alex1`
  only if the directory exists with appropriate perms) and falls back
  to `/opt/kyc/logs/metrics/`. One or the other should always be
  populated after a successful run.

### Uninstall

```bash
sudo systemctl disable --now kycai-offsite-sync.timer
sudo rm /etc/systemd/system/kycai-offsite-sync.service /etc/systemd/system/kycai-offsite-sync.timer
sudo systemctl daemon-reload
```

