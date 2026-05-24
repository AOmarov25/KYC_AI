#!/usr/bin/env bash
set -euo pipefail

: "${BACKUP_DIR:=./backups}"
: "${COMPOSE_FILE:=docker-compose.yml}"
: "${COMPOSE_FILE_PROD:=docker-compose.prod.yml}"
: "${DRY_RUN:=0}"

_ts() { date -u +"%Y%m%dT%H%M%SZ"; }

log() { printf '[dr] %s\n' "$*"; }

run() {
  if [[ "$DRY_RUN" == "1" ]]; then
    log "DRY_RUN: $*"
    return 0
  fi
  "$@"
}

compose() {
  run docker compose -f "$COMPOSE_FILE" -f "$COMPOSE_FILE_PROD" "$@"
}

require_cmd() {
  command -v "$1" >/dev/null 2>&1 || {
    echo "Missing required command: $1" >&2
    exit 1
  }
}

ensure_backup_dir() {
  mkdir -p "$BACKUP_DIR" "$BACKUP_DIR"/postgres "$BACKUP_DIR"/redis "$BACKUP_DIR"/vault
}

encrypt_file_if_key_set() {
  local input="$1"
  if [[ -n "${BACKUP_ENCRYPTION_KEY:-}" ]]; then
    require_cmd openssl
    local out="${input}.enc"
    run openssl enc -aes-256-cbc -pbkdf2 -salt -in "$input" -out "$out" -k "$BACKUP_ENCRYPTION_KEY"
    run shred -u "$input"
    log "encrypted backup: $out"
  fi
}
