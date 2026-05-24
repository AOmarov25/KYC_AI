#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck source=scripts/dr/common.sh
source "$ROOT_DIR/scripts/dr/common.sh"

if [[ "$DRY_RUN" != "1" ]]; then
  require_cmd docker
fi

: "${PG_BACKUP:?Set PG_BACKUP path}"
: "${REDIS_BACKUP:?Set REDIS_BACKUP path}"
: "${VAULT_BACKUP:?Set VAULT_BACKUP path}"

decrypt_if_needed() {
  local input="$1"
  if [[ "$input" == *.enc ]]; then
    : "${BACKUP_ENCRYPTION_KEY:?Set BACKUP_ENCRYPTION_KEY to decrypt .enc files}"
    require_cmd openssl
    local out="${input%.enc}"
    run openssl enc -d -aes-256-cbc -pbkdf2 -in "$input" -out "$out" -k "$BACKUP_ENCRYPTION_KEY"
    echo "$out"
  else
    echo "$input"
  fi
}

PG_SRC="$(decrypt_if_needed "$PG_BACKUP")"
REDIS_SRC="$(decrypt_if_needed "$REDIS_BACKUP")"
VAULT_SRC="$(decrypt_if_needed "$VAULT_BACKUP")"

log "restoring Postgres from $PG_SRC"
run docker compose -f "$COMPOSE_FILE" -f "$COMPOSE_FILE_PROD" exec -T postgres \
  sh -lc 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "DROP SCHEMA public CASCADE; CREATE SCHEMA public;"'
if [[ "$DRY_RUN" == "1" ]]; then
  log "DRY_RUN: restore postgres from $PG_SRC"
else
  gunzip -c "$PG_SRC" | docker compose -f "$COMPOSE_FILE" -f "$COMPOSE_FILE_PROD" exec -T postgres \
    sh -lc 'psql -U "$POSTGRES_USER" "$POSTGRES_DB"'
fi

log "restoring Redis from $REDIS_SRC"
run docker compose -f "$COMPOSE_FILE" -f "$COMPOSE_FILE_PROD" cp "$REDIS_SRC" redis:/data/dump.rdb
run docker compose -f "$COMPOSE_FILE" -f "$COMPOSE_FILE_PROD" restart redis

log "restoring Vault from $VAULT_SRC"
run docker compose -f "$COMPOSE_FILE" -f "$COMPOSE_FILE_PROD" cp "$VAULT_SRC" vault:/tmp/vault-restore.tar.gz
run docker compose -f "$COMPOSE_FILE" -f "$COMPOSE_FILE_PROD" exec -T vault \
  sh -lc 'rm -rf /vault/file/* && tar -xzf /tmp/vault-restore.tar.gz -C /vault && rm -f /tmp/vault-restore.tar.gz'
run docker compose -f "$COMPOSE_FILE" -f "$COMPOSE_FILE_PROD" restart vault

log "restore completed"
