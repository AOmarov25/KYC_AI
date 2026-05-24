#!/usr/bin/env bash
# One-shot host bootstrap for the kyc sandbox.
#
# Idempotent. Run with sudo. Performs three steps:
#
#   1. Install + load the AppArmor profile deployment/sandbox/apparmor-kyc-sandbox.
#   2. Add iptables DOCKER-USER rules that isolate the sandbox-egress
#      bridge: outbound is allowed only to the squid proxy
#      (10.42.53.184:3128) over the ZeroTier link; all other RFC1918
#      targets on Alex1 are dropped.
#   3. Persist rules via iptables-save so they survive reboot.
#
# userns-remap is NOT enabled here — that's a separate maintenance
# window with a dedicated runbook (see docs/ops/sandbox-runbook.md §2).
# Everything P6 does here is non-destructive and reversible.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
AA_PROFILE="$SCRIPT_DIR/apparmor-kyc-sandbox"
AA_TARGET=/etc/apparmor.d/kyc-sandbox

SANDBOX_NET_CIDR="172.31.100.0/24"
SQUID_IP="10.42.53.184"
SQUID_PORT=3128

log() { printf '[bootstrap] %s %s\n' "$(date -u +%H:%M:%SZ)" "$*"; }

require_root() {
    if [[ "$(id -u)" -ne 0 ]]; then
        echo "must run as root" >&2; exit 1
    fi
}

install_apparmor() {
    if ! command -v apparmor_parser >/dev/null; then
        log "apparmor_parser not found — skipping AA (host may not use AppArmor)"
        return 0
    fi
    install -m 0644 "$AA_PROFILE" "$AA_TARGET"
    apparmor_parser -r -W "$AA_TARGET"
    aa-status 2>/dev/null | grep -q 'kyc-sandbox' \
        && log "AppArmor profile kyc-sandbox loaded" \
        || log "WARN: kyc-sandbox not visible in aa-status"
}

install_iptables() {
    # We put rules in DOCKER-USER so docker's own NAT chain re-runs keep them.
    # Flow: any packet leaving the sandbox bridge (source in 172.31.100.0/24)
    #       -> allow to squid IP:3128
    #       -> drop to RFC1918 / link-local
    #       -> allow everything else (public internet — handled by squid in
    #          practice; this is the safety catch).
    local chain=DOCKER-USER

    # First, scrub any prior kyc rules so re-runs don't end up with stale
    # ordering. We tag with a comment for cheap matching.
    while iptables -L "$chain" -n --line-numbers 2>/dev/null \
            | awk '/kyc-sandbox-egress/ {print $1}' \
            | sort -rn \
            | head -1 \
            | grep -q '^[0-9]'; do
        local n
        n=$(iptables -L "$chain" -n --line-numbers \
            | awk '/kyc-sandbox-egress/ {print $1}' \
            | sort -rn \
            | head -1)
        iptables -D "$chain" "$n"
        log "iptables: removed stale rule at line $n"
    done

    # Now insert in the order that produces the desired top-down evaluation:
    # ACCEPT-squid must be at the top, the DROPs below.
    #
    # Strategy: append all DROPs first, then INSERT the ACCEPT-squid at
    # position 1. This guarantees ACCEPT precedes every DROP regardless of
    # what other rules already live in DOCKER-USER.

    iptables -A "$chain" -s "$SANDBOX_NET_CIDR" -d 10.0.0.0/8     \
        -m comment --comment "kyc-sandbox-egress drop priv1" -j DROP
    iptables -A "$chain" -s "$SANDBOX_NET_CIDR" -d 172.16.0.0/12  \
        -m comment --comment "kyc-sandbox-egress drop priv2" -j DROP
    iptables -A "$chain" -s "$SANDBOX_NET_CIDR" -d 192.168.0.0/16 \
        -m comment --comment "kyc-sandbox-egress drop priv3" -j DROP
    iptables -A "$chain" -s "$SANDBOX_NET_CIDR" -d 169.254.0.0/16 \
        -m comment --comment "kyc-sandbox-egress drop linklocal" -j DROP

    iptables -I "$chain" 1 -s "$SANDBOX_NET_CIDR" -d "$SQUID_IP" \
        -p tcp --dport "$SQUID_PORT" \
        -m comment --comment "kyc-sandbox-egress allow squid" -j ACCEPT
    log "iptables: ACCEPT squid pinned at top of $chain"

    # Persist across reboots.
    if command -v netfilter-persistent >/dev/null; then
        netfilter-persistent save
        log "iptables rules saved via netfilter-persistent"
    elif command -v iptables-save >/dev/null; then
        iptables-save >/etc/iptables/rules.v4 2>/dev/null \
            || log "WARN: could not persist iptables (no /etc/iptables/rules.v4)"
    fi
}

main() {
    require_root
    install_apparmor
    install_iptables
    log "sandbox host bootstrap complete"
}

main "$@"
