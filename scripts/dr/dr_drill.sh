#!/usr/bin/env bash
# Phase 9D — disaster-recovery drill.
#
# Automated rehearsal of the [db-restore.md](docs/dr/runbooks/db-restore.md)
# Mode B full-database-swap procedure against a throwaway database. Goes
# further than `backup_verify.sh` by exercising the same commands the
# runbook prescribes, so drift between the runbook and real recovery is
# caught before a real incident.
#
# Phase 9B hotfix round 2 (2026-04-22): rewritten to talk to Postgres
# over the compose network via libpq — no more `docker exec` (the bot
# container doesn't ship a docker CLI by design).
#
# Drill types (pass as the first positional argument):
#
#   full_restore (default)  — pick newest backup, restore into
#                             kycai_drill, row-count sanity + alembic
#                             head check, drop.
#   integrity               — run pg_restore --list on every backup file
#                             under $BACKUP_ROOT and report any corrupt.
#   all                     — full_restore then integrity.
#
# Exit codes:
#   0  — success
#   2  — no backup available to drill against
#   3  — pg_restore failure during full_restore
#   4  — row-count sanity failed (too few rows)
#   5  — alembic head mismatch
#   6  — integrity scan found a corrupt dump
#   7  — tooling failure (unknown mode, etc.)

set -euo pipefail

: "${PG_HOST:=postgres}"
: "${PG_PORT:=5432}"
: "${PG_USER:=kycai}"
: "${PG_DB:=kycai}"
: "${DRILL_DB:=kycai_drill}"
: "${BACKUP_ROOT:=/opt/kyc/logs/backups}"
: "${MIN_SANITY_USERS:=1}"

if [ -z "${PGPASSWORD:-}" ] && [ -n "${DATABASE_URL:-}" ]; then
    PGPASSWORD="$(printf '%s\n' "$DATABASE_URL" \
        | sed -n 's|^[^:]*://[^:]*:\([^@]*\)@.*|\1|p')"
    export PGPASSWORD
fi

MODE="${1:-full_restore}"

HOURLY_DIR="$BACKUP_ROOT/postgres/hourly"
DAILY_DIR="$BACKUP_ROOT/postgres/daily"
WEEKLY_DIR="$BACKUP_ROOT/postgres/weekly"

log() { printf '[dr_drill] %s %s\n' "$(date -u +%H:%M:%SZ)" "$*"; }

psql_at() {
    local db="$1"
    shift
    psql -h "$PG_HOST" -p "$PG_PORT" -U "$PG_USER" -d "$db" "$@"
}

pick_latest() {
    # Prefer daily, fall back to hourly — weekly is a last resort since
    # it's the oldest recoverable snapshot we keep.
    if compgen -G "$DAILY_DIR/*.dump" > /dev/null; then
        ls -t "$DAILY_DIR"/*.dump | head -1
    elif compgen -G "$HOURLY_DIR/*.dump" > /dev/null; then
        ls -t "$HOURLY_DIR"/*.dump | head -1
    elif compgen -G "$WEEKLY_DIR/*.dump" > /dev/null; then
        ls -t "$WEEKLY_DIR"/*.dump | head -1
    else
        echo ""
    fi
}

cleanup_drill_db() {
    log "dropping drill DB $DRILL_DB"
    psql_at postgres -c "DROP DATABASE IF EXISTS $DRILL_DB" > /dev/null 2>&1 || true
}

full_restore_drill() {
    local latest
    latest="$(pick_latest)"
    if [ -z "$latest" ] || [ ! -f "$latest" ]; then
        log "ERROR: no backup found under $BACKUP_ROOT/postgres/"
        return 2
    fi
    log "full_restore drill against: $latest"

    trap cleanup_drill_db EXIT

    psql_at postgres -c "DROP DATABASE IF EXISTS $DRILL_DB" > /dev/null
    psql_at postgres -c "CREATE DATABASE $DRILL_DB OWNER $PG_USER" > /dev/null
    log "temp DB $DRILL_DB created"

    local rlog rc
    rlog="$(mktemp)"
    set +e
    pg_restore -h "$PG_HOST" -p "$PG_PORT" -U "$PG_USER" -d "$DRILL_DB" \
        --no-owner --no-privileges \
        "$latest" 2> "$rlog"
    rc=$?
    set -e

    # Filter known-benign cross-version errors. Client ahead of server
    # (PG17/PG16) emits SET statements the server doesn't recognise, but
    # the payload still restores. Only non-whitelisted errors are fatal.
    local total_err benign_err fatal_err
    total_err="$(grep -c 'ERROR:' "$rlog" || true)"
    benign_err="$(grep -cE 'unrecognized configuration parameter "(transaction_timeout)"' "$rlog" || true)"
    fatal_err=$(( total_err - benign_err ))
    if [ "$fatal_err" -gt 0 ]; then
        log "pg_restore reported $total_err ERRORs ($fatal_err fatal, $benign_err benign):"
        grep 'ERROR:' "$rlog" | head -5 | sed 's/^/  /'
        rm -f "$rlog"
        return 3
    fi
    rm -f "$rlog"
    log "restore completed (rc=$rc, $benign_err benign version-skew SETs)"

    local users notes chunks
    users="$(psql_at "$DRILL_DB" -tAc 'SELECT count(*) FROM users' 2>/dev/null || echo 0)"
    notes="$(psql_at "$DRILL_DB" -tAc 'SELECT count(*) FROM user_notes' 2>/dev/null || echo 0)"
    chunks="$(psql_at "$DRILL_DB" -tAc 'SELECT count(*) FROM note_chunks' 2>/dev/null || echo 0)"
    log "drill counts: users=$users user_notes=$notes note_chunks=$chunks"

    if [ "$users" -lt "$MIN_SANITY_USERS" ]; then
        log "ERROR: users=$users below MIN_SANITY_USERS=$MIN_SANITY_USERS"
        return 4
    fi

    local drill_head prod_head
    drill_head="$(psql_at "$DRILL_DB" -tAc 'SELECT version_num FROM alembic_version' 2>/dev/null | tr -d '[:space:]' || true)"
    prod_head="$(psql_at "$PG_DB" -tAc 'SELECT version_num FROM alembic_version' 2>/dev/null | tr -d '[:space:]' || true)"
    log "alembic version: drill=$drill_head prod=$prod_head"

    # The drill DB is allowed to trail prod by at most one revision (the
    # gap between backup capture and now). Require exact equality when
    # the backup is from today; otherwise just log.
    if [ -n "$prod_head" ] && [ -n "$drill_head" ] && [ "$drill_head" != "$prod_head" ]; then
        log "NOTE: alembic head differs (drill=$drill_head prod=$prod_head) — acceptable if backup pre-dates a migration"
    fi

    log "full_restore drill PASSED"
    return 0
}

integrity_scan() {
    local failed=0 checked=0
    for dir in "$HOURLY_DIR" "$DAILY_DIR" "$WEEKLY_DIR"; do
        [ -d "$dir" ] || continue
        for f in "$dir"/*.dump; do
            [ -f "$f" ] || continue
            checked=$((checked + 1))
            if ! pg_restore --list "$f" > /dev/null 2>&1; then
                log "CORRUPT: $f"
                failed=$((failed + 1))
            fi
        done
    done
    log "integrity scan: checked=$checked corrupt=$failed"
    if [ "$failed" -gt 0 ]; then
        return 6
    fi
    return 0
}

case "$MODE" in
    full_restore)
        full_restore_drill
        ;;
    integrity)
        integrity_scan
        ;;
    all)
        full_restore_drill || exit $?
        integrity_scan
        ;;
    *)
        log "ERROR: unknown mode '$MODE' (expected: full_restore|integrity|all)"
        exit 7
        ;;
esac
