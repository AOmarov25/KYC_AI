# Running External Diagnostics from Outside Alex1

When `api.kycai.net` is misbehaving, the first thing to do is probe it
from an **external client** — i.e., a client that is not on Alex1 or
Alex2 and not behind the Mihomo DNS sinkhole. Alex1 and Alex2 both
resolve `api.kycai.net` to fake-IP `198.18.0.150` (Mihomo) and route
outbound HTTPS through a local Mihomo proxy at `127.0.0.1:7890`, so a
naïve `curl https://api.kycai.net/...` from either host is a **false
negative** — you'll see 502 / timeout even when the real path is
healthy.

This document lists four practical ways to run an external probe. Pick
whichever one you can execute fastest.

---

## Method 1 — Your phone on cellular data (fastest)

**Prerequisites:** none.

1. Turn WiFi OFF on your phone. Confirm you're on cellular (no VPN
   active either).
2. Open a browser and navigate to:
   - [https://api.kycai.net/api/v1/health](https://api.kycai.net/api/v1/health) → expect JSON `{"status":"ok","version":"v1"}`
   - [https://api.kycai.net/docs](https://api.kycai.net/docs) → expect Swagger UI
   - [https://api.kycai.net/api/v1/notes](https://api.kycai.net/api/v1/notes) → expect 401 (no auth supplied)

If all three work, the public API is healthy.

Screenshot the `/api/v1/health` response before closing the tab — it's
the easiest piece of ground-truth evidence to share in a debug thread.

---

## Method 2 — Any laptop / desktop on a clean network

**Prerequisites:** a terminal on a machine NOT on the Alex1 LAN and NOT
on a VPN back to Alex1. Coffee-shop WiFi, home WiFi without a Mihomo
pi-hole, a cloud-VM shell, a friend's computer — all work.

```bash
curl -sf https://api.kycai.net/api/v1/health
# expect: {"status":"ok","version":"v1"}
```

For the full check (DNS + TLS + health + OpenAPI + auth enforcement),
copy over the smoke-test script:

```bash
scp alex1:/opt/kyc/scripts/smoke-tests/external-api-check.sh /tmp/
bash /tmp/external-api-check.sh
# Or, if you can't scp, just cat it out and paste:
#   ssh alex1 'cat /opt/kyc/scripts/smoke-tests/external-api-check.sh' > /tmp/external-api-check.sh
```

Exit code 0 means all five checks passed.

---

## Method 3 — DoH + `--resolve` bypass from Alex1 (advanced)

**Prerequisites:** shell access on Alex1; `curl` with `--resolve` support
(standard curl has it). Use this when you can't easily get to a clean
network client right now.

### Why it works

Mihomo hijacks Alex1's UDP DNS on port 53 — even `dig @1.1.1.1` gets
sinkholed to fake-IP `198.18.0.150`. But Mihomo doesn't intercept
outbound TCP to `1.1.1.1:443`, and when curl is given `--noproxy '*'`
it bypasses the `ALL_PROXY=http://127.0.0.1:7890` env var. So we can:

1. Resolve `api.kycai.net` via DNS-over-HTTPS (TCP :443 to `1.1.1.1`),
   which bypasses the UDP-53 sinkhole.
2. Tell curl to connect to the resolved IP directly via `--resolve`,
   which bypasses Alex1's DNS lookup entirely.
3. Pass `--noproxy '*'` to bypass the Mihomo proxy.

The resulting request goes straight from Alex1's network stack to the
real Cloudflare edge — no Mihomo anywhere in the path.

### Procedure

```bash
# 1. Resolve via DoH (no UDP-53, no Mihomo)
REAL_IP=$(curl --noproxy '*' -sH 'accept: application/dns-json' \
    'https://1.1.1.1/dns-query?name=api.kycai.net&type=A' \
  | python3 -c "import json,sys;print(json.load(sys.stdin)['Answer'][0]['data'])")
echo "Resolved api.kycai.net → $REAL_IP"

# 2. Probe with --resolve + --noproxy
curl --noproxy '*' --resolve "api.kycai.net:443:$REAL_IP" \
     -sv --max-time 15 \
     https://api.kycai.net/api/v1/health
```

### How to interpret the result

- `HTTP/2 200` + JSON body → external path is healthy. You just
  confirmed what a phone on cellular would see.
- `HTTP/2 502 error code: 502` → edge reached the Cloudflare account,
  but Cloudflare couldn't reach the origin. Next: walk
  [docs/dr/runbooks/tunnel-infrastructure.md §3](tunnel-infrastructure.md) (tunnel-host
  checks).
- TLS handshake error / `Connection refused` → DoH resolution worked
  but TCP 443 to the returned IP is blocked. Check egress firewall.
- `curl: (6) Could not resolve host` or "1.1.1.1 unreachable" →
  Alex1 doesn't have outbound 443 at all; this is a local-network
  problem, not an api.kycai.net problem.

### Caveats

- The 502 result is **one PoP at one moment**. Cloudflare edge caches
  5xx responses briefly and different PoPs can have independent state,
  so a single 502 from a DoH-bypass probe isn't conclusive —
  retry once after ~60 s.
- **Ground truth is always a probe from a truly external client**
  (method 1 or 2). If you get 502 here but a phone gets 200, trust the
  phone.

---

## Method 4 — External VPS / other non-Mihomo host

**Prerequisites:** SSH access to any host that is NOT on the Alex1 LAN
and NOT Mihomo-hijacked.

Two candidates that typically qualify:

- **Alex2** — CLAUDE.md says Alex1 has SSH to `alex2` with key auth.
  However, Alex2 is Mihomo-hijacked too (confirmed earlier: `dig
  api.kycai.net` on Alex2 returns `198.18.0.150`). So Alex2 is **not**
  a clean client by default. Only use it if you've confirmed its DNS
  resolver is independent of Mihomo.
- **Any cloud VPS** you have SSH access to, e.g. a Hetzner/DO/Linode
  box — these are clean by default.

Then:

```bash
ssh <clean-host> 'bash -s' < /opt/kyc/scripts/smoke-tests/external-api-check.sh
```

Or if the host has the script already:

```bash
ssh <clean-host> 'bash /opt/kyc/scripts/smoke-tests/external-api-check.sh'
```

Exit code 0 → all five checks passed.

---

## Summary decision tree

```
Is api.kycai.net down?
 │
 ├─ Have a phone nearby with cellular?      → Method 1 (30 s)
 ├─ Have a clean laptop/VPS with terminal?  → Method 2 (1 min)
 ├─ Only Alex1 available, need a probe NOW? → Method 3 (2 min)
 └─ Need to automate it or re-run regularly? → Method 4 + cron on a
                                                clean host
```

Whichever method you pick, the authoritative signal is a **200 OK with
JSON body `{"status":"ok","version":"v1"}`**. Anything else, or no
response: walk [docs/dr/runbooks/tunnel-infrastructure.md §3](tunnel-infrastructure.md).

---

## Related

- [scripts/smoke-tests/external-api-check.sh](../../../scripts/smoke-tests/external-api-check.sh) — the portable probe script (methods 2 and 4)
- [docs/dr/runbooks/tunnel-infrastructure.md](tunnel-infrastructure.md) — what to do when the external probe fails
- [docs/dr/runbooks/api-v1-deployment.md](api-v1-deployment.md) — api-v1 container on Alex1 (origin side)
- [docs/dr/emergency-contacts.md](../emergency-contacts.md) — who to reach
