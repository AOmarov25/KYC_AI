#!/usr/bin/env bash
# Run the Phase C.0 planner eval harness.
#
# Calls into the kyc-telegram-bot-1 container so the planner reaches
# LiteLLM (and thence kus-reasoning) over the Docker bridge. Exits
# non-zero when pass rate < 70%, matching the harness's own exit code.
#
# Usage:
#   bash scripts/run_planner_eval.sh
#   bash scripts/run_planner_eval.sh | tee logs/planner-eval-$(date -u +%Y%m%d-%H%M%S).log

set -euo pipefail

: "${BOT_CONTAINER:=kyc-telegram-bot-1}"
: "${REPO_ROOT:=/opt/kyc}"

log() { printf '[planner_eval] %s %s\n' "$(date -u +%H:%M:%SZ)" "$*"; }

if ! docker inspect "$BOT_CONTAINER" > /dev/null 2>&1; then
    log "ERROR: container '$BOT_CONTAINER' not found"
    exit 1
fi

log "syncing eval source into container…"
docker exec "$BOT_CONTAINER" mkdir -p /app/src/kycai/eval
docker cp "$REPO_ROOT/src/kycai/eval/planner_eval.py" \
    "$BOT_CONTAINER:/app/src/kycai/eval/planner_eval.py"

log "running eval (20 cases, concurrency=3) — this takes ~60–90s"
docker exec "$BOT_CONTAINER" python -m kycai.eval.planner_eval
