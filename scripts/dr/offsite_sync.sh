#!/usr/bin/env bash
# Phase 9B hotfix round 2 — host-side offsite backup sync to Alex2.
#
# Invoked by the systemd timer `kycai-offsite-sync.timer` every 15
# minutes. Mirrors `/opt/kyc/logs/backups/` (all tiers: postgres hourly
# / daily / weekly + vault) to Alex2 over Tailscale using the existing
# host SSH identity. Host-level instead of inside-bot because the bot
# container has no SSH binary or keys (by design).
#
# Writes a prometheus textfile-collector metric so the RPO gap is
# visible on the Grafana dashboard + Prometheus alerts.

set -euo pipefail

: "${SOURCE:=/opt/kyc/logs/backups/}"
: "${DEST_HOST:=alex2}"
: "${DEST_PATH:=/data/kyc/backups/kycai/}"
: "${LOG_DIR:=/opt/kyc/logs}"

LOG_FILE="$LOG_DIR/offsite-sync-$(date -u +%Y%m%d).log"

# Prometheus textfile collector paths — the first exists when
# node_exporter is installed with --collector.textfile.directory set to
# /var/lib/node_exporter/textfile_collector (Debian default). Fallback
# goes under /opt/kyc/logs/metrics/ which the in-stack Prometheus can
# also scrape if we wire it up later.
METRIC_FILE="/var/lib/node_exporter/textfile_collector/kycai_offsite_sync.prom"
METRIC_FILE_ALT="/opt/kyc/logs/metrics/kycai_offsite_sync.prom"

log() { printf '[offsite_sync] %s %s\n' "$(date -u +%H:%M:%SZ)" "$*" >> "$LOG_FILE"; }

emit_metric() {
    local status="$1"
    local timestamp
    timestamp="$(date +%s)"

    local body
    body="$(cat <<EOF
# HELP kycai_offsite_sync_last_run_timestamp Unix timestamp of last offsite sync attempt
# TYPE kycai_offsite_sync_last_run_timestamp gauge
kycai_offsite_sync_last_run_timestamp ${timestamp}
# HELP kycai_offsite_sync_last_success_timestamp Unix timestamp of last successful offsite sync
# TYPE kycai_offsite_sync_last_success_timestamp gauge
kycai_offsite_sync_last_success_timestamp ${timestamp}
# HELP kycai_offsite_sync_last_run_status 1=success, 0=failure
# TYPE kycai_offsite_sync_last_run_status gauge
kycai_offsite_sync_last_run_status ${status}
EOF
    )"

    # On failure, only emit last_run_timestamp + status (leave the
    # last_success_timestamp gauge alone so alerts can compare it to now).
    if [ "$status" -eq 0 ]; then
        body="$(cat <<EOF
# HELP kycai_offsite_sync_last_run_timestamp Unix timestamp of last offsite sync attempt
# TYPE kycai_offsite_sync_last_run_timestamp gauge
kycai_offsite_sync_last_run_timestamp ${timestamp}
# HELP kycai_offsite_sync_last_run_status 1=success, 0=failure
# TYPE kycai_offsite_sync_last_run_status gauge
kycai_offsite_sync_last_run_status ${status}
EOF
        )"
    fi

    local target
    if [ -d "$(dirname "$METRIC_FILE")" ] && [ -w "$(dirname "$METRIC_FILE")" ]; then
        target="$METRIC_FILE"
    else
        mkdir -p "$(dirname "$METRIC_FILE_ALT")"
        target="$METRIC_FILE_ALT"
    fi
    # Atomic replace so scrapers never see a half-written file.
    printf '%s\n' "$body" > "$target.tmp"
    mv "$target.tmp" "$target"
}

mkdir -p "$LOG_DIR"

log "START source=$SOURCE dest=${DEST_HOST}:${DEST_PATH}"

if [ ! -d "$SOURCE" ]; then
    log "ERROR: source $SOURCE does not exist"
    emit_metric 0
    exit 1
fi

rsync_once() {
    rsync -az --delete --timeout=120 \
        -e "ssh -o ConnectTimeout=10 -o BatchMode=yes" \
        "$SOURCE" "${DEST_HOST}:${DEST_PATH}" 2>&1
}

# One retry — transient network blips over Tailscale are common enough
# to be worth a second attempt but not enough to justify more.
if ! OUT="$(rsync_once)"; then
    log "first attempt failed, sleeping 10s and retrying"
    printf '%s\n' "$OUT" >> "$LOG_FILE"
    sleep 10
    if ! OUT="$(rsync_once)"; then
        log "second attempt failed — giving up"
        printf '%s\n' "$OUT" >> "$LOG_FILE"
        emit_metric 0
        exit 2
    fi
fi

log "SUCCESS"
printf '%s\n' "$OUT" | tail -5 >> "$LOG_FILE"
emit_metric 1

exit 0
