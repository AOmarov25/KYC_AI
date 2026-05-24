#!/usr/bin/env bash
# Phase 9D — Alembic sanity gate.
#
# Refuses to proceed if the DB's alembic_version row diverges from the
# head on disk, or if any table that a pending migration would create
# already has rows. This is the guard that, had it existed on
# 2026-04-22, would have blocked the Phase 9C Commit 11 silent-truncate
# incident before it happened.
#
# Called from:
#   - scripts/pre_rebuild_snapshot.sh (hard gate before --force-recreate)
#   - operator ad hoc: bash scripts/alembic_sanity.sh
#
# Exit codes:
#   0  — safe: DB head matches versions/ on disk
#   1  — tooling failure (docker, psql)
#   2  — version_num diverges: DB trails on-disk head
#   3  — version_num ahead of disk (forgotten migration file?)
#   4  — a target table of a pending migration already has rows
#        (silent-truncate risk)

set -euo pipefail

: "${PG_CONTAINER:=kyc-postgres-1}"
: "${PG_USER:=kycai}"
: "${PG_DB:=kycai}"
: "${ALEMBIC_VERSIONS_DIR:=/opt/kyc/src/kycai/db/alembic/versions}"

# Tables whose `create_table` in migrations would silently blow away
# production data if run against a populated DB. Sourced from the 9C
# incident — add new tables here when new migrations ship.
# Phase 10 adds `note_links` (10B) and `note_revisions` (10C); Phase 11A
# adds `user_api_keys`; Phase 12 adds `subscription_events`; Phase B.3
# adds `user_cloud_budget` + `cloud_call_log`; Phase C.0 adds
# `subagent_runs`; Phase 25 adds `chat_invites` + `chat_members` +
# `project_members` — keep this list current with every migration.
KNOWN_GUARDED_TABLES=(users user_notes note_chunks note_links note_revisions user_api_keys subscription_events user_cloud_budget cloud_call_log subagent_runs chat_invites chat_members project_members)

log() { printf '[alembic_sanity] %s %s\n' "$(date -u +%H:%M:%SZ)" "$*"; }

if ! docker exec "$PG_CONTAINER" pg_isready -U "$PG_USER" -d "$PG_DB" > /dev/null 2>&1; then
    log "ERROR: postgres not ready at $PG_CONTAINER"
    exit 1
fi

# ── DB head ──────────────────────────────────────────────────────────────────
DB_HEAD="$(docker exec "$PG_CONTAINER" psql -U "$PG_USER" -d "$PG_DB" \
    -tAc "SELECT version_num FROM alembic_version" 2>/dev/null | tr -d '[:space:]' || true)"

if [ -z "$DB_HEAD" ]; then
    log "ERROR: alembic_version row missing — this DB has never been stamped"
    exit 2
fi

# ── disk head ────────────────────────────────────────────────────────────────
if [ ! -d "$ALEMBIC_VERSIONS_DIR" ]; then
    log "ERROR: versions directory not found: $ALEMBIC_VERSIONS_DIR"
    exit 1
fi

# The file head is the lexicographically-last revision file. This works
# because the project numbers migrations monotonically (0001_..., 0002_...).
DISK_HEAD="$(ls "$ALEMBIC_VERSIONS_DIR"/*.py 2>/dev/null | \
    grep -v __pycache__ | \
    xargs -n1 basename | \
    sed 's/\.py$//' | \
    sort | \
    tail -1 || true)"

if [ -z "$DISK_HEAD" ]; then
    log "ERROR: no revision files under $ALEMBIC_VERSIONS_DIR"
    exit 1
fi

log "DB head=$DB_HEAD | disk head=$DISK_HEAD"

# ── comparisons ──────────────────────────────────────────────────────────────

if [ "$DB_HEAD" = "$DISK_HEAD" ]; then
    log "PASS: DB is at disk head"
    exit 0
fi

# DB trails disk → pending migrations will run on next boot.
if [ "$DB_HEAD" \< "$DISK_HEAD" ]; then
    log "WARN: DB trails disk (pending migrations: $DB_HEAD → $DISK_HEAD)"

    # Check each guarded table: if a migration would try to create it
    # and it already has rows, refuse to proceed.
    risky=0
    for tbl in "${KNOWN_GUARDED_TABLES[@]}"; do
        rows="$(docker exec "$PG_CONTAINER" psql -U "$PG_USER" -d "$PG_DB" \
            -tAc "SELECT count(*) FROM $tbl" 2>/dev/null || echo "MISSING")"
        case "$rows" in
            MISSING)
                log "  table $tbl MISSING — migration will create it normally"
                ;;
            0)
                log "  table $tbl exists but is empty — migration create_table is safe"
                ;;
            *)
                log "  table $tbl has $rows row(s) — create_table would TRUNCATE"
                risky=1
                ;;
        esac
    done

    if [ "$risky" -eq 1 ]; then
        log "FAIL: pending migrations would silent-truncate a populated table."
        log "Remediation: either stamp DB to $DISK_HEAD (if schema already matches)"
        log "             or take a pre_rebuild_snapshot and run migrations manually."
        exit 4
    fi

    log "OK: pending migrations are safe to run (no populated targets)"
    exit 0
fi

# DB ahead of disk → migration file was deleted?
log "ERROR: DB head $DB_HEAD is AHEAD of disk head $DISK_HEAD"
log "Possible cause: a migration file was deleted but the DB was not downgraded."
exit 3
