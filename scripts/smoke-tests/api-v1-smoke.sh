#!/usr/bin/env bash
# End-to-end smoke test for the Phase 11.5 /api/v1 surface.
#
# Layered: first the local ZT path (the service itself), then Traefik
# (internal path), then the external Cloudflare Tunnel. Early failures
# short-circuit — if local is down, external can't work and reporting
# its status adds noise.
#
# Exit codes are distinct so CI / cron can classify:
#   1   local health failing (api-v1 container or its upstream)
#   2   OpenAPI path count mismatch (deployment serving wrong image)
#   3   auth not enforced (security regression)
#   4   Traefik internal path broken (label or provider issue)
#   5   external tunnel failing (operator escalation, not a code issue)

set -euo pipefail

# The HTTP proxy env is set by Mihomo for the Telegram API egress path,
# but it intercepts loopback / ZT traffic too. Explicitly clear it for
# the loopback / ZT checks.
unset ALL_PROXY HTTP_PROXY HTTPS_PROXY http_proxy https_proxy all_proxy

ZT_URL="http://10.42.53.183:8001"
TRAEFIK_URL="http://127.0.0.1"           # Traefik listens on :80
EXT_URL="https://api.kycai.net"
NOPROXY=(--noproxy '*')

log() { printf '[%s] %s\n' "$(date -u +%H:%M:%SZ)" "$*"; }
fail() { printf '[%s] FAIL: %s\n' "$(date -u +%H:%M:%SZ)" "$*" >&2; exit "$1"; }

log "=== 1. Local health (via ZeroTier IP) ==="
if ! body=$(curl -sf --max-time 5 "${NOPROXY[@]}" "${ZT_URL}/api/v1/health"); then
  fail 1 "local /api/v1/health failed — api-v1 container down or crash-looping"
fi
echo "  body: ${body}"
log "OK"

log ""
log "=== 2. OpenAPI lists all 17 v1 paths ==="
v1_count=$(curl -sf --max-time 5 "${NOPROXY[@]}" "${ZT_URL}/openapi.json" \
  | python3 -c "
import json, sys
spec = json.load(sys.stdin)
print(sum(1 for p in spec['paths'] if p.startswith('/api/v1')))
")
echo "  v1 endpoints: ${v1_count} (expected: 17)"
[ "${v1_count}" = "17" ] || fail 2 "endpoint count mismatch — deployed image is stale"
log "OK"

log ""
log "=== 3. Auth enforcement ==="
status=$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 "${NOPROXY[@]}" "${ZT_URL}/api/v1/notes")
echo "  unauthenticated: HTTP ${status} (expected: 401)"
[ "${status}" = "401" ] || fail 3 "no auth header did not return 401"

status=$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 "${NOPROXY[@]}" \
  -H 'Authorization: Bearer invalid_key_format' \
  "${ZT_URL}/api/v1/notes")
echo "  invalid key: HTTP ${status} (expected: 401)"
[ "${status}" = "401" ] || fail 3 "invalid Bearer token did not return 401"
log "OK"

log ""
log "=== 4. Traefik internal path (PathPrefix /api/v1) ==="
status=$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 "${NOPROXY[@]}" "${TRAEFIK_URL}/api/v1/health")
echo "  via Traefik :80: HTTP ${status} (expected: 200)"
[ "${status}" = "200" ] || fail 4 "Traefik routing broken — check Docker labels on api-v1 service"
log "OK"

log ""
log "=== 5. External via Cloudflare Tunnel ==="
# Deliberately re-enable the proxy for the external hop — the Mihomo DNS
# sinkhole breaks HTTPS resolution for many domains, but for api.kycai.net
# the resolution path goes via CF so a direct curl with --noproxy works
# as long as api.kycai.net isn't in the Mihomo fake-IP table. The default
# behavior works.
ext_status=$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 "${NOPROXY[@]}" "${EXT_URL}/api/v1/health" || echo "000")
echo "  via api.kycai.net: HTTP ${ext_status} (expected: 200)"
case "${ext_status}" in
  200)
    log "OK — Phase 11.5 end-to-end LIVE"
    ;;
  502|503|504)
    cat <<EOF

Local OK, external failing with ${ext_status}. This is the tunnel layer,
not the app. Operator triage (in order):
  1. ssh root@45.12.255.56 'systemctl status cloudflared'
  2. Confirm tunnel config: api.kycai.net → http://10.42.53.183:8001
  3. From VPS, ping Alex1 ZT IP 10.42.53.183
  4. Review Cloudflare Dashboard → Networks → Tunnels → gateway-kycai
EOF
    fail 5 "external 5xx — tunnel/daemon/ZT issue, not a code problem"
    ;;
  *)
    fail 5 "external returned unexpected HTTP ${ext_status}"
    ;;
esac
