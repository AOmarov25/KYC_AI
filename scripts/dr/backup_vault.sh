#!/usr/bin/env bash
# Phase 9B — daily vault tarball with retention + offsite sync.
#
# Creates a gzipped tarball of every user's vault directory
# (workspace/<telegram_id>/vault/), prunes the local retention window,
# and rsyncs to Alex2 over Tailscale.
#
# Unlike backup_postgres.sh this runs once per day — note content is only
# written through the repository layer which always flushes on commit, and
# the Phase 8B chunk/embedding data is rebuildable from the .md files.
#
# Idempotent: tarball filename carries a UTC timestamp; the daily cron
# promotion copy is refreshed on each run, not appended.

set -euo pipefail

# ── config ───────────────────────────────────────────────────────────────────
: "${WORKSPACE_ROOT:=/opt/kyc/data/workspaces}"
: "${BACKUP_ROOT:=/opt/kyc/logs/backups}"
: "${OFFSITE_HOST:=alex2}"
: "${OFFSITE_DIR:=/data/kyc/backups/kycai}"
: "${RETAIN_DAYS:=14}"

VAULT_DIR="$BACKUP_ROOT/vault"
mkdir -p "$VAULT_DIR"

TIMESTAMP="$(date -u +%Y%m%d-%H%M%S)"
DATE_ONLY="$(date -u +%Y%m%d)"

log() { printf '[backup_vault] %s %s\n' "$(date -u +%H:%M:%SZ)" "$*"; }

if [ ! -d "$WORKSPACE_ROOT" ]; then
    log "WARN: workspace root $WORKSPACE_ROOT missing — producing empty tarball"
    mkdir -p "$WORKSPACE_ROOT"
fi

# ── tar ──────────────────────────────────────────────────────────────────────
TARBALL="$VAULT_DIR/vault-${TIMESTAMP}.tar.gz"
log "tar -czf $TARBALL (root=$WORKSPACE_ROOT)"

# Tar the parent so paths in the archive stay relative to the workspace root.
tar --owner=0 --group=0 --numeric-owner \
    -C "$(dirname "$WORKSPACE_ROOT")" \
    -czf "$TARBALL" \
    "$(basename "$WORKSPACE_ROOT")"

# ── integrity check ─────────────────────────────────────────────────────────
log "verifying tarball via tar -tzf"
if ! tar -tzf "$TARBALL" > /dev/null 2>&1; then
    log "ERROR: tarball $TARBALL failed integrity check"
    rm -f "$TARBALL"
    exit 1
fi

SIZE_BYTES="$(stat -c%s "$TARBALL")"
ENTRY_COUNT="$(tar -tzf "$TARBALL" | wc -l)"
log "verified OK ($SIZE_BYTES bytes, $ENTRY_COUNT entries)"

# ── daily promotion ─────────────────────────────────────────────────────────
DAILY_FILE="$VAULT_DIR/vault-${DATE_ONLY}.tar.gz"
cp "$TARBALL" "$DAILY_FILE"
log "daily snapshot: $DAILY_FILE"

# ── retention ───────────────────────────────────────────────────────────────
log "pruning tarballs older than ${RETAIN_DAYS}d"
find "$VAULT_DIR" -name 'vault-*.tar.gz' -mtime "+$RETAIN_DAYS" -delete

# ── offsite sync ────────────────────────────────────────────────────────────
if [ -n "${OFFSITE_HOST:-}" ]; then
    log "rsync → $OFFSITE_HOST:$OFFSITE_DIR/vault/"
    if rsync -az --delete \
        "$VAULT_DIR/" \
        "$OFFSITE_HOST:$OFFSITE_DIR/vault/" 2>&1 | tail -20; then
        log "offsite sync OK"
    else
        log "WARN: offsite sync failed (local tarball retained)"
    fi
else
    log "OFFSITE_HOST empty — skipping offsite sync"
fi

log "done: $DAILY_FILE"
