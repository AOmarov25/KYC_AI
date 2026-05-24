#!/usr/bin/env bash
# Reset per-user daily tool quotas for the eval suite.
#
# The Phase 6A eval fires 40 cases sequentially; each case's user_id is
# "eval-<case.id>" which hashes into a synthetic integer tid. After a
# full run those tids carry search/fetch counters in Redis that will
# block the next run until TTL expires (24h). This utility wipes just
# those keys (not real-user quotas) so the next eval can start fresh.
#
# Safety: the script lists the keys it's about to delete and asks for
# confirmation unless --yes is passed.
#
# Usage:
#   bash scripts/eval_quota_reset.sh           # interactive preview
#   bash scripts/eval_quota_reset.sh --yes     # non-interactive

set -euo pipefail

: "${REDIS_CONTAINER:=kyc-redis-1}"
: "${EVAL_CASE_PREFIXES:=eval-}"

log() { printf '[eval_quota_reset] %s %s\n' "$(date -u +%H:%M:%SZ)" "$*"; }

# Compute the tid for each known eval case via the same hash the
# tool_executor uses. We ask the bot container to do it because it has
# the kycai code + hashlib on the right python.
log "computing eval tids from kycai.eval.dataset..."
EVAL_TIDS="$(docker exec kyc-telegram-bot-1 python3 -c '
import hashlib
from kycai.eval.dataset import all_cases
for case in all_cases():
    user_id = f"eval-{case.id}"
    digest = hashlib.sha256(user_id.encode()).digest()
    tid = int.from_bytes(digest[:4], "big") & 0x7FFFFFFF
    print(tid)
')"

if [ -z "$EVAL_TIDS" ]; then
    log "ERROR: could not compute eval tids"
    exit 1
fi

# Collect the quota keys that match those tids.
log "scanning redis for matching quota keys..."
keys_to_delete=()
for tid in $EVAL_TIDS; do
    for tool in search fetch; do
        key="quota:${tool}:${tid}"
        exists="$(docker exec "$REDIS_CONTAINER" redis-cli EXISTS "$key")"
        if [ "$exists" = "1" ]; then
            keys_to_delete+=("$key")
        fi
    done
done

if [ "${#keys_to_delete[@]}" -eq 0 ]; then
    log "nothing to do — no eval-* quota keys found"
    exit 0
fi

log "keys that will be deleted (${#keys_to_delete[@]}):"
printf '  %s\n' "${keys_to_delete[@]}"

if [ "${1:-}" != "--yes" ]; then
    printf "\nProceed? [y/N] "
    read -r answer
    case "$answer" in
        y|Y|yes|YES) ;;
        *) log "aborted"; exit 0 ;;
    esac
fi

for key in "${keys_to_delete[@]}"; do
    docker exec "$REDIS_CONTAINER" redis-cli DEL "$key" > /dev/null
done

log "deleted ${#keys_to_delete[@]} eval-quota keys"
