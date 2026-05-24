# Runbook: Vault Files Corruption / Missing

Workspace vault files on `/data/workspaces/<telegram_id>/vault/*.md`
are missing, zero-byte, or contain garbage. The Postgres row for the
note is fine (this is the DB-row-present-file-absent case); the
complementary case (file-present-row-absent) is the orphan-file
scenario handled by the `orphan_detection` job.

---

## 1. Trigger

- User reports "I can see my note in /note list but opening it fails."
- Bot logs: `FileNotFoundError` or `VaultPathError` when reading a
  note.
- Metric: `kycai_vault_search_empty_results_total` jumps while
  `kycai_vault_notes_active_total` is unchanged.
- Filesystem monitor: `/data/workspaces/**` disk usage dropped
  unexpectedly.

## 2. Detection signals

```bash
# How many workspace dirs do we have?
ls /opt/kyc/data/workspaces/ | wc -l

# Row count matches file count?
docker exec kyc-postgres-1 psql -U kycai -d kycai -c \
    "SELECT count(*) FROM user_notes WHERE deleted_at IS NULL;"
find /opt/kyc/data/workspaces -type f -name "*.md" | wc -l

# Zero-byte files (often the corruption signature)
find /opt/kyc/data/workspaces -type f -name "*.md" -size 0

# Recent bot errors mentioning vault paths
docker logs kyc-telegram-bot-1 --since 1h 2>&1 | \
    grep -iE "VaultPathError|FileNotFoundError.*vault"
```

## 3. Immediate containment

```bash
# Stop the bot so reads and writes on the vault pause
docker compose stop telegram-bot

# Snapshot whatever is left in the vault before recovery touches it
tar czf /opt/kyc/logs/forensics/vault-pre-recovery-$(date -u +%Y%m%d-%H%M%S).tar.gz \
    -C /opt/kyc/data workspaces
```

Don't stop the `rag-indexer` / `metrics-exporter` — they don't write
vault files, and keeping them up means the metric signals keep flowing.

## 4. Recovery procedure

### Step 1 — pick a vault backup

```bash
# Latest daily tarball (Phase 9B cadence)
ls -t /opt/kyc/logs/backups/vault/vault-*.tar.gz | head -3

# If the local tarball is corrupt or missing, pull from Alex2 offsite
ssh alex2 'ls -t /data/kyc/backups/kycai/vault/' | head -3
# rsync pulls from offsite if local is corrupt
rsync -avP alex2:/data/kyc/backups/kycai/vault/vault-YYYYMMDD.tar.gz \
    /opt/kyc/logs/backups/vault/
```

### Step 2 — restore into a staging directory

```bash
STAGE=/opt/kyc/logs/vault-restore-$(date -u +%Y%m%d-%H%M%S)
mkdir -p "$STAGE"
tar xzf /opt/kyc/logs/backups/vault/vault-YYYYMMDD.tar.gz -C "$STAGE"
# Sanity: file count + a random md file looks right
find "$STAGE" -name "*.md" | wc -l
head "$STAGE"/workspaces/*/vault/*.md 2>&1 | head -20
```

### Step 3 — reconcile against the DB

```bash
# For each user_note in DB, check the corresponding file exists in staging
docker exec kyc-postgres-1 psql -U kycai -d kycai -tA -c \
    "SELECT u.telegram_id, n.slug
     FROM user_notes n JOIN users u ON u.id = n.user_id
     WHERE n.deleted_at IS NULL;" | \
    while IFS='|' read -r tg slug; do
        f="$STAGE/workspaces/$tg/vault/$slug.md"
        [ -f "$f" ] || echo "MISSING IN BACKUP: $f"
    done
```

If every note has a backup file, proceed; if not, escalate per
"partial-loss" below.

### Step 4 — swap the vault

```bash
# Move the live vault aside
mv /opt/kyc/data/workspaces /opt/kyc/data/workspaces.broken-$(date -u +%Y%m%d-%H%M%S)

# Promote staging to live
mv "$STAGE/workspaces" /opt/kyc/data/workspaces

# Re-run the orphan detection and RAG reindex to catch any drift
docker exec kyc-telegram-bot-1 python -m kycai.jobs.orphan_detection --once
docker exec kyc-telegram-bot-1 python -m kycai.jobs.rag_reindex_repair --once
```

### Partial loss (some notes missing from backup)

If reconciliation showed notes that exist in the DB but not in the
backup, the DB row was created *after* the backup snapshot. Options:

1. **Accept the loss for post-backup notes** — the DB row is effectively
   orphaned. Mark `deleted_at` and notify the affected users.
2. **Try Alex2 offsite** — sometimes the offsite has a fresher tarball
   than local (rsync race).
3. **Try to reconstruct from RAG chunks** — `note_chunks.content` has
   the text. Not a full restore (frontmatter is lost), but for critical
   data it can be a fallback.

## 5. Verification

```bash
# File count + DB row count agree (within the time between backup and now)
ls /opt/kyc/data/workspaces/*/vault/*.md 2>/dev/null | wc -l

# No zero-byte files
find /opt/kyc/data/workspaces -type f -name "*.md" -size 0 | wc -l  # expect 0

# RAG search works
docker compose up -d telegram-bot
# Telegram: /note search <known term>
```

## 6. Post-incident action items

- [ ] Identify the cause: disk failure? rogue process? manual `rm`?
- [ ] If disk failure, treat hardware as suspect per
      [db-corruption.md](db-corruption.md) §6.
- [ ] Confirm vault backup cadence (currently daily) is still right for
      the data scale.
- [ ] Review `docker-compose.yml` bind mount permissions — the vault
      should be writable only by the bot user.

## 7. RTO / RPO achieved

| Date | Loss type | RPO | RTO | Notes |
|---|---|---|---|---|
| — | — | — | — | Not yet exercised in production — drill 2026-Q3 planned |
