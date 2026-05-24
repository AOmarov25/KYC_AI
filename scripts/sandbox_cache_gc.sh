#!/usr/bin/env bash
# Weekly GC for shared sandbox caches (pip / apt / npm).
#
# Invoked via cron (see docs/ops/sandbox-runbook.md). Prunes each volume
# when its on-disk footprint exceeds the soft cap; otherwise leaves alone
# to maximize cache hit rate.
#
# Soft caps (reasonable for a single-host dev stack):
#   pip  = 10 GB
#   apt  =  4 GB
#   npm  =  6 GB

set -euo pipefail

MAX_PIP_MB=10240
MAX_APT_MB=4096
MAX_NPM_MB=6144

check_and_prune() {
    local vol="$1" cap_mb="$2" prune_cmd="$3"
    local size_mb
    size_mb=$(docker run --rm -v "$vol":/c alpine sh -c 'du -sm /c 2>/dev/null | cut -f1' || echo 0)
    if [[ "$size_mb" -gt "$cap_mb" ]]; then
        echo "[gc] $vol: ${size_mb} MB > ${cap_mb} MB cap → pruning"
        docker run --rm -v "$vol":/c alpine sh -c "$prune_cmd"
        local after_mb
        after_mb=$(docker run --rm -v "$vol":/c alpine sh -c 'du -sm /c | cut -f1')
        echo "[gc] $vol: now ${after_mb} MB"
    else
        echo "[gc] $vol: ${size_mb} MB (under ${cap_mb} MB cap, skipping)"
    fi
}

check_and_prune kyc-sandbox-pip "$MAX_PIP_MB" 'rm -rf /c/http /c/http-v2 /c/wheels 2>/dev/null || true'
check_and_prune kyc-sandbox-apt "$MAX_APT_MB" 'find /c -name "*.deb" -mtime +14 -delete 2>/dev/null || true'
check_and_prune kyc-sandbox-npm "$MAX_NPM_MB" 'rm -rf /c/_cacache /c/_logs 2>/dev/null || true'
