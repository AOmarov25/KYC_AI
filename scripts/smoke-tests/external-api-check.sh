#!/usr/bin/env bash
# external-api-check.sh — external reachability probe for api.kycai.net
#
# Purpose
#   Verify that https://api.kycai.net is serving the Phase 11 /api/v1
#   surface to the public internet. Unlike scripts/smoke-tests/api-v1-smoke.sh
#   (which tests the on-box ZeroTier-bound origin 10.42.53.183:8001), this
#   script tests the FULL PATH: Cloudflare edge → operator-managed tunnel
#   host → ZeroTier → Alex1 → kyc-api-v1-1.
#
# IMPORTANT — where to run this
#   Copy this script to a host that is NOT behind the Mihomo DNS sinkhole,
#   then run it there. Examples of valid hosts:
#     - Your mobile phone on cellular data (Termux + bash, or SSH to a
#       clean shell and paste this script)
#     - A laptop on a coffee-shop WiFi (NOT connected via VPN back to
#       Alex1's network)
#     - Any external VPS or cloud instance
#
#   Running this from Alex1 or Alex2 produces a FALSE NEGATIVE: Mihomo
#   sinkholes `api.kycai.net` to fake-IP 198.18.0.150, and curl through
#   the ALL_PROXY env var will be forwarded through the local Mihomo
#   proxy instead of the real Cloudflare edge. For a DoH-bypass variant
#   that works from Alex1, see docs/dr/runbooks/external-diagnostics.md
#   method 3.
#
# Expected output
#   All five checks green. Specifically:
#     1. DNS resolves api.kycai.net to a Cloudflare anycast IP (104.21.x
#        or 172.67.x typically).
#     2. TLS cert is valid and issued by a Cloudflare CA.
#     3. /api/v1/health → 200 OK {"status":"ok","version":"v1"}.
#     4. /openapi.json → JSON parseable, 17 paths under /api/v1.
#     5. /api/v1/notes without auth → 401.
#
# Usage
#   bash external-api-check.sh
#   TARGET=https://staging.api.kycai.net bash external-api-check.sh   # override target
#
# Exit codes
#   0   all checks passed
#   1   one or more checks failed (see output)

set -euo pipefail

TARGET="${TARGET:-https://api.kycai.net}"
TIMEOUT="${TIMEOUT:-10}"
HOST="${TARGET#https://}"
HOST="${HOST#http://}"
HOST="${HOST%%/*}"

fail_count=0

hr() { printf '%.s─' {1..60}; printf '\n'; }

pass() { printf '  ✓ %s\n' "$*"; }
warn() { printf '  ⚠ %s\n' "$*"; }
fail() { printf '  ✗ %s\n' "$*"; fail_count=$((fail_count + 1)); }

hr
echo "External API reachability check"
echo "Target: $TARGET"
echo "Host:   $HOST"
echo "Date:   $(date -u +%Y-%m-%dT%H:%M:%SZ)"
hr

# --- 1. DNS -----------------------------------------------------------------
echo
echo "1. DNS resolution"
if command -v dig >/dev/null 2>&1; then
    ips=$(dig +short +time=3 +tries=1 "$HOST" A 2>/dev/null | grep -E '^[0-9.]+$' | head -5)
elif command -v host >/dev/null 2>&1; then
    ips=$(host "$HOST" 2>/dev/null | awk '/has address/ {print $4}' | head -5)
elif command -v getent >/dev/null 2>&1; then
    ips=$(getent ahosts "$HOST" 2>/dev/null | awk '{print $1}' | sort -u | head -5)
else
    warn "no dig/host/getent available; skipping DNS check"
    ips=""
fi
if [ -n "$ips" ]; then
    echo "$ips" | sed 's/^/    /'
    # Mihomo sinkhole detection
    if echo "$ips" | grep -q '^198\.18\.0\.'; then
        fail "DNS returned Mihomo fake-IP (198.18.0.x) — you are running this from a Mihomo-hijacked host. Run from a clean network."
    else
        pass "DNS resolved to real IP(s)"
    fi
else
    fail "DNS resolution failed"
fi

# --- 2. TLS -----------------------------------------------------------------
echo
echo "2. TLS cert"
if command -v openssl >/dev/null 2>&1; then
    cert=$(echo | timeout "$TIMEOUT" openssl s_client \
             -servername "$HOST" -connect "$HOST:443" 2>/dev/null \
           | openssl x509 -noout -subject -issuer -dates 2>/dev/null || true)
    if [ -n "$cert" ]; then
        echo "$cert" | sed 's/^/    /'
        if echo "$cert" | grep -iq "cloudflare"; then
            pass "cert issued by Cloudflare"
        else
            warn "cert is valid but not issued by Cloudflare — check if this is expected"
        fi
    else
        fail "TLS handshake failed"
    fi
else
    warn "openssl not available; skipping TLS check"
fi

# --- 3. Health endpoint -----------------------------------------------------
echo
echo "3. Health endpoint"
health_body="$(mktemp)"
health_code=$(curl -s -o "$health_body" -w "%{http_code}" \
                   --max-time "$TIMEOUT" "$TARGET/api/v1/health" || echo "000")
echo "    HTTP $health_code"
if [ "$health_code" = "200" ]; then
    cat "$health_body" | sed 's/^/    /'
    if grep -q '"status":"ok"' "$health_body" && grep -q '"version":"v1"' "$health_body"; then
        pass "body contains status=ok version=v1"
    else
        fail "body missing expected fields"
    fi
else
    echo "    body:" && cat "$health_body" | sed 's/^/      /'
    fail "health endpoint returned HTTP $health_code (expected 200)"
fi
rm -f "$health_body"

# --- 4. OpenAPI spec --------------------------------------------------------
echo
echo "4. OpenAPI spec"
spec=$(curl -sf --max-time "$TIMEOUT" "$TARGET/openapi.json" 2>/dev/null || echo "")
if [ -n "$spec" ] && command -v python3 >/dev/null 2>&1; then
    count=$(printf '%s' "$spec" | python3 -c "
import json, sys
try:
    spec = json.load(sys.stdin)
    v1 = [p for p in spec.get('paths', {}) if p.startswith('/api/v1')]
    print(len(v1))
except Exception as e:
    print('0')
    sys.exit(1)
" 2>/dev/null || echo 0)
    echo "    v1 endpoints: $count"
    if [ "$count" -ge 17 ]; then
        pass "OpenAPI spec has ≥17 /api/v1 endpoints"
    elif [ "$count" -gt 0 ]; then
        warn "OpenAPI spec has only $count /api/v1 endpoints (expected 17 — may have changed in a later phase)"
    else
        fail "OpenAPI spec unreachable or malformed"
    fi
elif [ -n "$spec" ]; then
    warn "python3 not available to count v1 paths; spec was fetched though"
else
    fail "OpenAPI spec unreachable"
fi

# --- 5. Auth enforcement ----------------------------------------------------
echo
echo "5. Auth enforcement (/api/v1/notes without credentials should 401)"
auth_code=$(curl -s -o /dev/null -w "%{http_code}" \
                 --max-time "$TIMEOUT" "$TARGET/api/v1/notes" || echo "000")
echo "    HTTP $auth_code"
if [ "$auth_code" = "401" ]; then
    pass "auth enforces 401 on missing credentials"
else
    fail "auth returned HTTP $auth_code (expected 401) — check middleware"
fi

# --- Summary ----------------------------------------------------------------
echo
hr
if [ "$fail_count" -eq 0 ]; then
    echo "ALL CHECKS PASSED — api.kycai.net external path is healthy."
    exit 0
else
    echo "$fail_count CHECK(S) FAILED — see output above. Next: docs/dr/runbooks/tunnel-infrastructure.md §3 (Emergency procedures)."
    exit 1
fi
