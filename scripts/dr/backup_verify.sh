#!/usr/bin/env bash
# Phase 9B — monthly restore verification drill.
#
# Picks the freshest Postgres backup, restores it into an isolated
# kycai_verify database, runs sanity counts, compares to the live
# database (±DRIFT_TOLERANCE_PCT), and drops the temp DB. Detects
# bit-rot on the hot backup path before it becomes a real incident.
#
# Phase 9B hotfix round 2 (2026-04-22): rewritten to talk to Postgres
# over the compose network via libpq — no more `docker exec` (the bot
# container doesn't ship a docker CLI by design). Matches the pattern
# established by the round-1 rewrite of ``backup_postgres.sh``.
#
# Exits 0 on success, non-zero on any divergence or tooling failure.
# The Python wrapper in kycai.jobs.backup consumes this exit code to
# drive the backup_verify_success gauge.

set -euo pipefail

# ── config ───────────────────────────────────────────────────────────────────
# Libpq-style connection. When running under APScheduler inside the
# telegram-bot container, `postgres` resolves via compose DNS.
: "${PG_HOST:=postgres}"
: "${PG_PORT:=5432}"
: "${PG_USER:=kycai}"
: "${PG_DB:=kycai}"
: "${VERIFY_DB:=kycai_verify}"
: "${BACKUP_ROOT:=/opt/kyc/logs/backups}"
: "${DRIFT_TOLERANCE_PCT:=10}"

# Derive PGPASSWORD from DATABASE_URL when not set explicitly — matches
# backup_postgres.sh so a single env-var set covers the whole DR surface.
if [ -z "${PGPASSWORD:-}" ] && [ -n "${DATABASE_URL:-}" ]; then
    PGPASSWORD="$(printf '%s\n' "$DATABASE_URL" \
        | sed -n 's|^[^:]*://[^:]*:\([^@]*\)@.*|\1|p')"
    export PGPASSWORD
fi

DAILY_DIR="$BACKUP_ROOT/postgres/daily"
HOURLY_DIR="$BACKUP_ROOT/postgres/hourly"

log() { printf '[backup_verify] %s %s\n' "$(date -u +%H:%M:%SZ)" "$*"; }

psql_at() {
    # psql against the specified DB. Caller is responsible for -c / -tAc.
    local db="$1"
    shift
    psql -h "$PG_HOST" -p "$PG_PORT" -U "$PG_USER" -d "$db" "$@"
}

# ── pick newest backup ───────────────────────────────────────────────────────
LATEST=""
if compgen -G "$DAILY_DIR/*.dump" > /dev/null; then
    LATEST="$(ls -t "$DAILY_DIR"/*.dump | head -1)"
elif compgen -G "$HOURLY_DIR/*.dump" > /dev/null; then
    log "no daily dumps yet — falling back to latest hourly"
    LATEST="$(ls -t "$HOURLY_DIR"/*.dump | head -1)"
fi

if [ -z "$LATEST" ] || [ ! -f "$LATEST" ]; then
    log "ERROR: no backup found under $DAILY_DIR or $HOURLY_DIR"
    exit 2
fi
log "restoring from: $LATEST"

# ── drop + create temp DB ───────────────────────────────────────────────────
# Cleanup trap is idempotent — safe if CREATE DATABASE itself failed.
cleanup() {
    log "dropping temp DB $VERIFY_DB"
    psql_at postgres -c "DROP DATABASE IF EXISTS $VERIFY_DB" > /dev/null 2>&1 || true
}
trap cleanup EXIT

psql_at postgres -c "DROP DATABASE IF EXISTS $VERIFY_DB" > /dev/null
psql_at postgres -c "CREATE DATABASE $VERIFY_DB OWNER $PG_USER" > /dev/null
log "temp DB $VERIFY_DB created"

# ── restore ─────────────────────────────────────────────────────────────────
# pg_restore can exit non-zero on benign warnings (e.g. extensions that
# already exist on the target). Capture stderr and make the ERROR: line
# count the authoritative signal.
RESTORE_LOG="$(mktemp)"
set +e
pg_restore -h "$PG_HOST" -p "$PG_PORT" -U "$PG_USER" -d "$VERIFY_DB" \
    --no-owner --no-privileges \
    "$LATEST" 2> "$RESTORE_LOG"
RC=$?
set -e

if [ "$RC" -ne 0 ]; then
    # Filter known-benign cross-version errors. Postgres client in the bot
    # container can be ahead of the server (PG17 client / PG16 server), in
    # which case pg_dump emits SET statements for settings the server
    # doesn't recognise. pg_restore logs them as ERROR: but the payload
    # still restores. Only non-whitelisted errors are fatal.
    TOTAL_ERR="$(grep -c 'ERROR:' "$RESTORE_LOG" || true)"
    BENIGN_ERR="$(grep -cE 'unrecognized configuration parameter "(transaction_timeout)"' "$RESTORE_LOG" || true)"
    FATAL_ERR=$(( TOTAL_ERR - BENIGN_ERR ))
    if [ "$FATAL_ERR" -gt 0 ]; then
        log "pg_restore reported $TOTAL_ERR errors ($FATAL_ERR fatal, $BENIGN_ERR benign):"
        grep 'ERROR:' "$RESTORE_LOG" | head -5 | sed 's/^/  /'
        rm -f "$RESTORE_LOG"
        exit 3
    fi
    log "pg_restore warnings acceptable (rc=$RC, $BENIGN_ERR benign version-skew SETs)"
fi
rm -f "$RESTORE_LOG"

# ── sanity queries + drift check ────────────────────────────────────────────
count_in() {
    local db="$1" table="$2"
    psql_at "$db" -tAc "SELECT count(*) FROM $table" 2> /dev/null || echo 0
}

PROD_USERS="$(count_in "$PG_DB" users)"
VERIFY_USERS="$(count_in "$VERIFY_DB" users)"
PROD_NOTES="$(count_in "$PG_DB" user_notes)"
VERIFY_NOTES="$(count_in "$VERIFY_DB" user_notes)"

log "users: prod=$PROD_USERS verify=$VERIFY_USERS"
log "user_notes: prod=$PROD_NOTES verify=$VERIFY_NOTES"

within_tolerance() {
    local a="$1" b="$2"
    if [ "$a" -eq 0 ] && [ "$b" -eq 0 ]; then
        return 0
    fi
    if [ "$a" -eq 0 ] || [ "$b" -eq 0 ]; then
        return 1
    fi
    local diff max pct
    diff=$(( a > b ? a - b : b - a ))
    max=$(( a > b ? a : b ))
    pct=$(( diff * 100 / max ))
    [ "$pct" -le "$DRIFT_TOLERANCE_PCT" ]
}

if ! within_tolerance "$PROD_USERS" "$VERIFY_USERS"; then
    log "ERROR: users drift beyond ${DRIFT_TOLERANCE_PCT}%"
    exit 4
fi
if ! within_tolerance "$PROD_NOTES" "$VERIFY_NOTES"; then
    log "ERROR: user_notes drift beyond ${DRIFT_TOLERANCE_PCT}%"
    exit 5
fi

log "verification OK: all counts within ${DRIFT_TOLERANCE_PCT}% tolerance"
exit 0
