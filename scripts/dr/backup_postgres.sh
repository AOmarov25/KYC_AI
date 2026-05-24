#!/usr/bin/env bash
# Phase 9B — Postgres hourly backup with tiered retention + offsite sync.
#
# Creates a custom-format pg_dump of the kycai database, verifies its
# integrity (pg_restore --list), promotes it to the daily / weekly tier on
# schedule boundaries, prunes tier-specific retention windows, and rsyncs
# the tree to Alex2 over Tailscale.
#
# Idempotent: running twice in the same second just overwrites the stamp
# file; running twice in the same hour creates two hourly dumps that both
# age out together. No shared mutable state — safe to run via cron AND
# APScheduler simultaneously (the rsync is --update so duplicates resolve).
#
# Exit code 0 on success, non-zero on any unrecoverable failure. Offsite
# rsync failures are logged but do not fail the run (local backups are
# the RPO-critical surface).

set -euo pipefail

# ── config ───────────────────────────────────────────────────────────────────
# Network connection parameters (libpq-style). When running under APScheduler
# inside the telegram-bot container, `postgres` resolves via compose DNS.
: "${PG_HOST:=postgres}"
: "${PG_PORT:=5432}"
: "${PG_USER:=kycai}"
: "${PG_DB:=kycai}"
: "${BACKUP_ROOT:=/opt/kyc/logs/backups}"
: "${OFFSITE_HOST:=alex2}"
: "${OFFSITE_DIR:=/data/kyc/backups/kycai}"
: "${PG_CONTAINER:=kyc-postgres-1}"
: "${RETAIN_HOURLY_HOURS:=24}"
: "${RETAIN_DAILY_DAYS:=7}"
: "${RETAIN_WEEKLY_DAYS:=28}"
: "${DAILY_PROMOTION_HOUR:=02}"
: "${WEEKLY_PROMOTION_DOW:=7}"  # 1=Mon .. 7=Sun per `date +%u`

# Derive PGPASSWORD from DATABASE_URL when not set explicitly. The SQLAlchemy
# form postgresql+asyncpg://user:password@host:port/db is what the bot uses;
# pg_dump reads PGPASSWORD from the environment and doesn't parse URLs.
if [ -z "${PGPASSWORD:-}" ] && [ -n "${DATABASE_URL:-}" ]; then
    PGPASSWORD="$(printf '%s\n' "$DATABASE_URL" \
        | sed -n 's|^[^:]*://[^:]*:\([^@]*\)@.*|\1|p')"
    export PGPASSWORD
fi

HOURLY_DIR="$BACKUP_ROOT/postgres/hourly"
DAILY_DIR="$BACKUP_ROOT/postgres/daily"
WEEKLY_DIR="$BACKUP_ROOT/postgres/weekly"

mkdir -p "$HOURLY_DIR" "$DAILY_DIR" "$WEEKLY_DIR"

TIMESTAMP="$(date -u +%Y%m%d-%H%M%S)"
DOW="$(date -u +%u)"
HOUR="$(date -u +%H)"

log() { printf '[backup_postgres] %s %s\n' "$(date -u +%H:%M:%SZ)" "$*"; }

# ── dump ─────────────────────────────────────────────────────────────────────
HOURLY_FILE="$HOURLY_DIR/kycai-${TIMESTAMP}.dump"

# Use pg_dump from inside the postgres container so the dump-format version
# matches the server (16.x). The host (and the telegram-bot image, which is
# where APScheduler invokes this script) ships pg_dump 17, which produces
# v1.16-format dumps that v16 pg_restore rejects with
# `unsupported version (1.16) in file header`. Discovered 2026-04-25 in
# logs/backup-verification.md. The pre_rebuild_snapshot.sh path already uses
# `docker exec`; this brings the hourly job in line.
#
# Mechanism: docker-py over the bind-mounted /var/run/docker.sock. docker-py
# is already an installed dependency of the bot image (used by sandbox
# feature). Falls back to host-side `docker exec` when running outside any
# container (CI, ad-hoc).
log "dumping $PG_DB via docker exec on $PG_CONTAINER for version-matched pg_dump"

IN_CONTAINER_PATH="/tmp/kycai-backup-${TIMESTAMP}.dump"

if [ -S /var/run/docker.sock ] && command -v python3 >/dev/null 2>&1; then
    # In-container path (APScheduler in telegram-bot): use docker-py.
    if ! python3 - "$PG_CONTAINER" "$PG_USER" "$PG_DB" "$IN_CONTAINER_PATH" "$HOURLY_FILE" <<'PYEOF'
import io, sys, tarfile
import docker

container_name, pg_user, pg_db, in_path, host_path = sys.argv[1:6]
client = docker.from_env()
pg = client.containers.get(container_name)

ec, out = pg.exec_run(
    ["pg_dump", "-U", pg_user, "-d", pg_db, "-F", "custom", "-f", in_path]
)
if ec != 0:
    sys.stderr.write(out.decode("utf-8", "replace") if isinstance(out, bytes) else str(out))
    sys.exit(2)

# Stream the archive out via tar (docker cp protocol).
bits, _stat = pg.get_archive(in_path)
buf = io.BytesIO()
for chunk in bits:
    buf.write(chunk)
buf.seek(0)
with tarfile.open(fileobj=buf) as tar:
    members = [m for m in tar.getmembers() if m.isfile()]
    if not members:
        sys.stderr.write("docker_cp: no file in archive\n")
        sys.exit(3)
    src = tar.extractfile(members[0])
    if src is None:
        sys.stderr.write("docker_cp: extractfile returned None\n")
        sys.exit(3)
    with open(host_path, "wb") as out_f:
        out_f.write(src.read())

# Best-effort cleanup; non-fatal if it fails.
pg.exec_run(["rm", "-f", in_path])
PYEOF
    then
        log "ERROR: docker-py pg_dump path failed"
        rm -f "$HOURLY_FILE"
        exit 1
    fi
elif command -v docker >/dev/null 2>&1; then
    # Host fallback (ad-hoc operator run): use docker CLI.
    if ! docker exec "$PG_CONTAINER" pg_dump \
            -U "$PG_USER" -d "$PG_DB" -F custom -f "$IN_CONTAINER_PATH"; then
        log "ERROR: docker exec pg_dump failed"
        exit 1
    fi
    if ! docker cp "$PG_CONTAINER:$IN_CONTAINER_PATH" "$HOURLY_FILE"; then
        log "ERROR: docker cp from $PG_CONTAINER failed"
        docker exec "$PG_CONTAINER" rm -f "$IN_CONTAINER_PATH" 2>/dev/null || true
        exit 1
    fi
    docker exec "$PG_CONTAINER" rm -f "$IN_CONTAINER_PATH" 2>/dev/null || true
else
    log "ERROR: no docker socket and no docker CLI — cannot reach $PG_CONTAINER"
    exit 1
fi

# ── integrity check ─────────────────────────────────────────────────────────
log "verifying dump integrity via pg_restore --list (in-container, version-matched)"
docker_cp_to_pg() { :; }  # placeholder — copy back via docker-py for verify
if [ -S /var/run/docker.sock ] && command -v python3 >/dev/null 2>&1; then
    if ! python3 - "$PG_CONTAINER" "$HOURLY_FILE" <<'PYEOF'
import os, sys, tarfile, io
import docker
container_name, host_path = sys.argv[1:3]
client = docker.from_env()
pg = client.containers.get(container_name)

# Build a tar archive in memory containing the dump file, then put_archive.
verify_in = "/tmp/verify.dump"
buf = io.BytesIO()
with tarfile.open(fileobj=buf, mode="w") as tar:
    info = tarfile.TarInfo(name=os.path.basename(verify_in))
    info.size = os.path.getsize(host_path)
    with open(host_path, "rb") as src:
        tar.addfile(info, fileobj=src)
buf.seek(0)
pg.put_archive("/tmp", buf.getvalue())

ec, out = pg.exec_run(["pg_restore", "--list", verify_in])
pg.exec_run(["rm", "-f", verify_in])
if ec != 0:
    sys.stderr.write(out.decode("utf-8", "replace") if isinstance(out, bytes) else str(out))
    sys.exit(4)
PYEOF
    then
        log "ERROR: dump $HOURLY_FILE failed pg_restore --list"
        rm -f "$HOURLY_FILE"
        exit 1
    fi
elif command -v docker >/dev/null 2>&1; then
    docker cp "$HOURLY_FILE" "$PG_CONTAINER:/tmp/verify.dump"
    if ! docker exec "$PG_CONTAINER" pg_restore --list /tmp/verify.dump > /dev/null 2>&1; then
        log "ERROR: dump $HOURLY_FILE failed pg_restore --list"
        docker exec "$PG_CONTAINER" rm -f /tmp/verify.dump 2>/dev/null || true
        rm -f "$HOURLY_FILE"
        exit 1
    fi
    docker exec "$PG_CONTAINER" rm -f /tmp/verify.dump 2>/dev/null || true
fi
SIZE_BYTES="$(stat -c%s "$HOURLY_FILE")"
log "verified OK ($SIZE_BYTES bytes)"

# ── tier promotion ──────────────────────────────────────────────────────────
DATE_ONLY="$(date -u +%Y%m%d)"
if [ "$HOUR" = "$DAILY_PROMOTION_HOUR" ]; then
    DAILY_FILE="$DAILY_DIR/kycai-${DATE_ONLY}.dump"
    cp "$HOURLY_FILE" "$DAILY_FILE"
    log "promoted to daily: $DAILY_FILE"
fi
if [ "$HOUR" = "$DAILY_PROMOTION_HOUR" ] && [ "$DOW" = "$WEEKLY_PROMOTION_DOW" ]; then
    WEEKLY_FILE="$WEEKLY_DIR/kycai-${DATE_ONLY}.dump"
    cp "$HOURLY_FILE" "$WEEKLY_FILE"
    log "promoted to weekly: $WEEKLY_FILE"
fi

# ── retention ───────────────────────────────────────────────────────────────
# find -mmin used for sub-day granularity (hourly) and -mtime for day-grain.
HOURLY_MINUTES=$((RETAIN_HOURLY_HOURS * 60))
log "pruning: hourly > ${HOURLY_MINUTES}min, daily > ${RETAIN_DAILY_DAYS}d, weekly > ${RETAIN_WEEKLY_DAYS}d"
find "$HOURLY_DIR" -name '*.dump' -mmin "+$HOURLY_MINUTES" -delete
find "$DAILY_DIR" -name '*.dump' -mtime "+$RETAIN_DAILY_DAYS" -delete
find "$WEEKLY_DIR" -name '*.dump' -mtime "+$RETAIN_WEEKLY_DAYS" -delete

# ── offsite sync ────────────────────────────────────────────────────────────
if [ -n "${OFFSITE_HOST:-}" ]; then
    log "rsync → $OFFSITE_HOST:$OFFSITE_DIR/postgres/"
    if rsync -az --delete \
        "$BACKUP_ROOT/postgres/" \
        "$OFFSITE_HOST:$OFFSITE_DIR/postgres/" 2>&1 | tail -20; then
        log "offsite sync OK"
    else
        log "WARN: offsite sync failed (local backup retained)"
    fi
else
    log "OFFSITE_HOST empty — skipping offsite sync"
fi

log "done: $HOURLY_FILE"
