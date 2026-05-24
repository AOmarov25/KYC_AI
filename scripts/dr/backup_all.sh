#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck source=scripts/dr/common.sh
source "$ROOT_DIR/scripts/dr/common.sh"

if [[ "$DRY_RUN" != "1" ]]; then
  require_cmd docker
fi
ensure_backup_dir
STAMP="$(_ts)"

log "starting backup run: $STAMP"

PG_FILE="$BACKUP_DIR/postgres/pg_${STAMP}.sql.gz"
if [[ "$DRY_RUN" == "1" ]]; then
  log "DRY_RUN: docker compose -f $COMPOSE_FILE -f $COMPOSE_FILE_PROD exec -T postgres sh -lc pg_dump ... | gzip > $PG_FILE"
else
  docker compose -f "$COMPOSE_FILE" -f "$COMPOSE_FILE_PROD" exec -T postgres \
    sh -lc 'pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"' | gzip > "$PG_FILE"
fi
encrypt_file_if_key_set "$PG_FILE"

REDIS_FILE="$BACKUP_DIR/redis/redis_${STAMP}.rdb"
run docker compose -f "$COMPOSE_FILE" -f "$COMPOSE_FILE_PROD" exec -T redis \
  sh -lc 'redis-cli BGSAVE && cp /data/dump.rdb /tmp/dump.rdb'
run docker compose -f "$COMPOSE_FILE" -f "$COMPOSE_FILE_PROD" cp redis:/tmp/dump.rdb "$REDIS_FILE"
run docker compose -f "$COMPOSE_FILE" -f "$COMPOSE_FILE_PROD" exec -T redis rm -f /tmp/dump.rdb
encrypt_file_if_key_set "$REDIS_FILE"

VAULT_FILE="$BACKUP_DIR/vault/vault_${STAMP}.tar.gz"
run docker compose -f "$COMPOSE_FILE" -f "$COMPOSE_FILE_PROD" exec -T vault \
  sh -lc 'tar -czf /tmp/vault-backup.tar.gz -C /vault file'
run docker compose -f "$COMPOSE_FILE" -f "$COMPOSE_FILE_PROD" cp vault:/tmp/vault-backup.tar.gz "$VAULT_FILE"
run docker compose -f "$COMPOSE_FILE" -f "$COMPOSE_FILE_PROD" exec -T vault rm -f /tmp/vault-backup.tar.gz
encrypt_file_if_key_set "$VAULT_FILE"

log "backup run complete"
