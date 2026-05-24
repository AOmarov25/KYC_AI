#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck source=scripts/dr/common.sh
source "$ROOT_DIR/scripts/dr/common.sh"

if [[ "$DRY_RUN" != "1" ]]; then
  require_cmd curl
fi
if [[ "$DRY_RUN" != "1" ]]; then
  require_cmd docker
fi

: "${READY_URL:=http://localhost/health/ready}"

check_status() {
  local expected="$1"
  if [[ "$DRY_RUN" == "1" ]]; then
    log "DRY_RUN: check $READY_URL expects HTTP $expected"
    return 0
  fi
  local got
  got="$(curl -sS -o /tmp/dr-ready.json -w "%{http_code}" "$READY_URL")"
  if [[ "$got" != "$expected" ]]; then
    echo "Expected HTTP $expected from $READY_URL, got $got" >&2
    cat /tmp/dr-ready.json >&2 || true
    return 1
  fi
  log "ready endpoint matched expected status: $expected"
}

scenario() {
  local svc="$1"
  local expected="$2"
  log "scenario: stop $svc -> expect $expected"
  run docker compose -f "$COMPOSE_FILE" -f "$COMPOSE_FILE_PROD" stop "$svc"
  sleep 8
  check_status "$expected"
  log "scenario: start $svc"
  run docker compose -f "$COMPOSE_FILE" -f "$COMPOSE_FILE_PROD" start "$svc"
  sleep 8
  check_status 200
}

check_status 200
scenario redis 503
scenario vault 503
scenario litellm-proxy 200

log "staging DR drill completed"
