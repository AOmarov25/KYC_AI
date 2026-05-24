#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

: "${BACKUP_INTERVAL_S:=86400}"
: "${RUN_ONCE:=0}"

run_backup() {
  "$ROOT_DIR/scripts/dr/backup_all.sh"
}

log() {
  printf '[backup-cron] %s\n' "$*"
}

while true; do
  log "starting scheduled backup"
  run_backup
  log "scheduled backup finished"

  if [[ "$RUN_ONCE" == "1" ]]; then
    break
  fi

  sleep "$BACKUP_INTERVAL_S"
done
