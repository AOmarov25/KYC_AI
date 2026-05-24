#!/usr/bin/env bash
# Phase 9D — pre-rebuild snapshot wrapper.
#
# Mandatory wrapper around any `docker compose up -d --force-recreate`
# that triggers Alembic on boot (the bot container does; other services
# don't, but running this is harmless against them). Was born from the
# Phase 9C Commit 11 silent-truncate incident.
#
# Steps, in order:
#   1. Run scripts/alembic_sanity.sh — hard gate on divergence.
#   2. Take a tagged pg_dump into logs/backups/postgres/pre-rebuild/.
#   3. Verify the dump with pg_restore --list.
#   4. Optionally recreate the target service(s) if any positional
#      arguments were passed.
#
# Usage:
#   scripts/pre_rebuild_snapshot.sh                 # snapshot only
#   scripts/pre_rebuild_snapshot.sh telegram-bot    # snapshot then recreate
#   SKIP_SANITY=1 scripts/pre_rebuild_snapshot.sh   # bypass sanity (dangerous — for drills only)
#
# Exit codes:
#   0  — all steps succeeded
#   1  — tooling failure
#   2  — alembic_sanity refused (propagates its exit code)
#   3  — pg_dump failed
#   4  — pg_restore --list failed (corrupt dump)

set -euo pipefail

: "${PG_CONTAINER:=kyc-postgres-1}"
: "${PG_USER:=kycai}"
: "${PG_DB:=kycai}"
: "${REPO_ROOT:=/opt/kyc}"
: "${SNAPSHOT_DIR:=$REPO_ROOT/logs/backups/postgres/pre-rebuild}"
: "${SANITY_SCRIPT:=$REPO_ROOT/scripts/alembic_sanity.sh}"
: "${SKIP_SANITY:=}"

log() { printf '[pre_rebuild] %s %s\n' "$(date -u +%H:%M:%SZ)" "$*"; }

# ── 1. alembic sanity ────────────────────────────────────────────────────────
if [ -n "$SKIP_SANITY" ]; then
    log "WARNING: SKIP_SANITY set — bypassing alembic_sanity.sh"
else
    if [ ! -x "$SANITY_SCRIPT" ]; then
        log "ERROR: sanity script not executable at $SANITY_SCRIPT"
        exit 1
    fi
    log "running alembic sanity gate"
    if ! "$SANITY_SCRIPT"; then
        rc=$?
        log "ABORT: alembic_sanity returned $rc — see output above"
        exit 2
    fi
fi

# ── 2. tagged pg_dump ────────────────────────────────────────────────────────
mkdir -p "$SNAPSHOT_DIR"

GIT_SHA="$(git -C "$REPO_ROOT" rev-parse --short HEAD 2>/dev/null || echo nogit)"
TIMESTAMP="$(date -u +%Y%m%d-%H%M%S)"
TAG="pre-rebuild-${TIMESTAMP}-${GIT_SHA}"
OUT_HOST="$SNAPSHOT_DIR/kycai-${TAG}.dump"
IN_CONTAINER="/tmp/kycai-${TAG}.dump"

log "dumping to $OUT_HOST"
if ! docker exec "$PG_CONTAINER" pg_dump \
        -U "$PG_USER" -d "$PG_DB" -F custom \
        -f "$IN_CONTAINER"; then
    log "ERROR: pg_dump failed"
    exit 3
fi

if ! docker cp "$PG_CONTAINER:$IN_CONTAINER" "$OUT_HOST"; then
    log "ERROR: docker cp from container failed"
    docker exec "$PG_CONTAINER" rm -f "$IN_CONTAINER" 2>/dev/null || true
    exit 3
fi
docker exec "$PG_CONTAINER" rm -f "$IN_CONTAINER"

# ── 3. verify dump ───────────────────────────────────────────────────────────
docker cp "$OUT_HOST" "$PG_CONTAINER:/tmp/verify-${TAG}.dump"
if ! docker exec "$PG_CONTAINER" pg_restore --list "/tmp/verify-${TAG}.dump" > /dev/null 2>&1; then
    log "ERROR: pg_restore --list failed — snapshot is corrupt"
    docker exec "$PG_CONTAINER" rm -f "/tmp/verify-${TAG}.dump"
    exit 4
fi
docker exec "$PG_CONTAINER" rm -f "/tmp/verify-${TAG}.dump"

SIZE="$(stat -c%s "$OUT_HOST")"
log "snapshot OK: $OUT_HOST ($SIZE bytes)"

# ── 4. optional recreate ─────────────────────────────────────────────────────
if [ "$#" -gt 0 ]; then
    log "recreating services: $*"
    (cd "$REPO_ROOT" && docker compose up -d --force-recreate "$@")
    log "recreate completed"
fi

log "done: $OUT_HOST"
