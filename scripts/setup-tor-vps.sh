#!/usr/bin/env bash
# Install kyc-tor on the kyc-egress VPS (Phase 27 C7).
#
# Architecture
# ------------
# This VPS is the dedicated egress gateway for the bot's darknet
# traffic (/onionKyc pipeline). Both Alex1 ISP (Mihomo VPN) and
# Alex2 ISP DPI'd Tor TLS at the certificate exchange — Tor never
# bootstrapped past 14% on either. The VPS sits on a clean ISP
# (German DC) with no Tor obstruction; bootstrap completes to 100%
# in ~4 seconds.
#
# Network topology
# ----------------
#   Alex1 (kus-internal docker net)
#     └─ kyc-onion → 10.42.53.184:9050 (over kyc-gateway ZeroTier)
#         └─ VPS (139219.com / public 45.12.255.56)
#             └─ kyc-tor docker container :9050 → real Tor circuits
#
# The SOCKS5 port is bound ONLY to the ZeroTier interface
# (10.42.53.184) — never exposed to the public internet. Auth comes
# from the ZT overlay's encrypted membership.
#
# Usage (run as root on the VPS)
# ------------------------------
#   curl -fsSL https://your-host/setup-tor-vps.sh | bash
# or rsync the script across + sudo bash.

set -euo pipefail

ZT_IP="${ZT_IP:-10.42.53.184}"
TOR_CONTAINER="${TOR_CONTAINER:-kyc-tor}"
TOR_IMAGE="${TOR_IMAGE:-kyc-tor:phase-27}"
WORKDIR="${WORKDIR:-/opt/kyc-tor}"

# ── 1. Docker ───────────────────────────────────────────────────────────────
if ! command -v docker >/dev/null 2>&1; then
    echo "[1/5] Installing docker..."
    curl -fsSL https://get.docker.com | sh
fi
docker --version

# ── 2. ZeroTier (must already be joined to kyc-gateway network) ─────────────
if ! command -v zerotier-cli >/dev/null 2>&1; then
    echo "[2/5] Installing zerotier..."
    curl -s https://install.zerotier.com | bash
fi
if ! zerotier-cli listnetworks 2>/dev/null | grep -q kyc-gateway; then
    echo "ERROR: VPS must be a member of the 'kyc-gateway' ZeroTier network." >&2
    echo "  Find the network ID on Alex1 with: zerotier-cli listnetworks" >&2
    echo "  Then on this VPS: zerotier-cli join <network-id>" >&2
    exit 1
fi

# Verify the expected ZT IP is bound on this host
if ! ip addr show 2>/dev/null | grep -q "$ZT_IP"; then
    echo "ERROR: ZeroTier IP $ZT_IP not assigned to this host." >&2
    echo "  Approve the VPS in ZeroTier Central or set the address manually." >&2
    exit 1
fi
echo "[2/5] ZeroTier OK ($ZT_IP)"

# ── 3. Tor config ───────────────────────────────────────────────────────────
mkdir -p "$WORKDIR"

cat > "$WORKDIR/torrc" <<'EOF'
# kyc-tor (Phase 27 C7) — runs on the kyc-egress VPS, SOCKS5 :9050
# bound to ZeroTier interface only. Direct ISP egress; no bridges
# or pluggable transports (the VPS sits outside any DPI zone).

DataDirectory /var/lib/tor

SOCKSPort 0.0.0.0:9050 IsolateDestAddr IsolateDestPort
ControlPort 127.0.0.1:9051
CookieAuthentication 1

Log notice stdout

LearnCircuitBuildTimeout 1
CircuitBuildTimeout 30
NewCircuitPeriod 30
MaxCircuitDirtiness 600
NumEntryGuards 3
KeepalivePeriod 60
EOF

cat > "$WORKDIR/Dockerfile" <<'EOF'
FROM debian:bookworm-slim
RUN apt-get update && \
    apt-get install -y --no-install-recommends tor curl ca-certificates && \
    apt-get clean && rm -rf /var/lib/apt/lists/*
USER debian-tor
EXPOSE 9050 9051
CMD ["/usr/bin/tor", "-f", "/etc/tor/torrc"]
EOF

# ── 4. Build + run ──────────────────────────────────────────────────────────
echo "[3/5] Building $TOR_IMAGE..."
docker build -t "$TOR_IMAGE" "$WORKDIR" >/dev/null

echo "[4/5] (re)launching $TOR_CONTAINER..."
docker rm -f "$TOR_CONTAINER" >/dev/null 2>&1 || true
docker run -d --name "$TOR_CONTAINER" --restart unless-stopped \
    -p "$ZT_IP:9050:9050" \
    -v "$WORKDIR/torrc:/etc/tor/torrc:ro" \
    -v kyc-tor-data:/var/lib/tor \
    "$TOR_IMAGE"

# ── 5. Bootstrap wait ───────────────────────────────────────────────────────
echo "[5/5] Waiting for Tor bootstrap (typically 4-10s)..."
for i in $(seq 1 36); do
    if docker logs "$TOR_CONTAINER" 2>&1 | grep -q "Bootstrapped 100"; then
        echo "  ✓ Tor bootstrapped"
        break
    fi
    sleep 5
    cur=$(docker logs "$TOR_CONTAINER" 2>&1 | grep -oE "Bootstrapped [0-9]+%" | tail -1)
    echo "  $cur"
done

echo
echo "==== kyc-tor ready ===="
echo "Set on Alex1 in docker-compose.models.v2.yml under kyc-onion:"
echo "    TOR_SOCKS_HOST: \"$ZT_IP\""
echo "    TOR_SOCKS_PORT: \"9050\""
echo
echo "Smoke test from any kus-internal container:"
echo "    docker exec kyc-onion curl -sS --socks5-hostname $ZT_IP:9050 \\"
echo "        https://check.torproject.org/ | grep Congratulations"
