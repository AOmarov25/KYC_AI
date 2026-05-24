# api.kycai.net Tunnel Infrastructure Runbook

> **Bus-factor mitigation — Phase 11.5.2 (2026-04-22).** This runbook exists
> so that anyone on the team (not only the primary operator) can keep
> `api.kycai.net` running. The fields below marked `_____` or
> `<fill: ...>` must be filled in by the operator before departure.
> Until they are filled, the bus-factor on `api.kycai.net` is 1.
>
> **Fill-in conventions (marathon-end wrap):**
> - `<fill: example>` — section 1 critical fields carry shape-of-answer
>   hints in the angle brackets. Replace the whole `<fill: ...>`
>   expression with your value.
> - `_____` — sections 2+ keep the original five-underscore placeholder;
>   fill with your value (no hint needed because the surrounding text
>   explains the field).
> - A KNOWN value already encoded inline (no brackets, no underscores)
>   is authoritative — do not overwrite it unless it's actually wrong.
>
> Related docs:
> - [docs/dr/runbooks/api-v1-deployment.md](api-v1-deployment.md) — api-v1 service on Alex1
> - [docs/dr/runbooks/external-diagnostics.md](external-diagnostics.md) — how to probe from outside Alex1
> - [docs/dr/emergency-contacts.md](../emergency-contacts.md) — who to reach
> - [scripts/smoke-tests/external-api-check.sh](../../../scripts/smoke-tests/external-api-check.sh) — external smoke test

---

## 1. Critical access information

### Active Cloudflare Tunnel host

This is the machine actually running the `cloudflared` daemon that serves
`api.kycai.net`. **It is NOT Alex1.** Alex1 runs its own cloudflared for
a separate, unrelated tunnel (`4576102d-…` / `vllm-api`, ingress
`api.matrixx.website` only).

- **Hostname:** `<fill: e.g., kyc-tunnel-vps.example.com or provider-internal name>`
- **Public IP:** `<fill: e.g., 203.0.113.42 — IPv4 the VPS exposes to the internet>`
- **SSH alias / how to reach it from Alex1:** `<fill: e.g., 'tunnel' from ~/.ssh/config, or the full command>`
- **SSH key path on Alex1:** `<fill: e.g., ~/.ssh/kyc-tunnel-vps_ed25519>`
- **Alternate SSH source (if Alex1 is unreachable):** `<fill: laptop hostname, Mac Mini, phone Termius, etc.>`
- **OS / distro / version:** `<fill: e.g., Ubuntu 22.04, Debian 12, Rocky 9>`
- **Cloud / hosting provider:** `<fill: e.g., Hetzner Cloud, DigitalOcean, Linode, Vultr, self-hosted>`
- **Hosting account owner:** `<fill: name or email — the human who pays the bill>`
- **Hosting account login URL:** `<fill: e.g., https://console.hetzner.cloud/>`

### Cloudflare tunnel

- **Tunnel UUID:** `<fill: efdcead6-928f-44ca-b651-7b4e5a92e6ae if current marathon-session context is correct — verify against cloudflared tunnel list on the tunnel host. **NOT** 4576102d-937e-4c04-a84b-8690127293a4, which is Alex1's unrelated vllm-api tunnel.>`
- **Tunnel name:** `<fill: e.g., kyc-api or kycai-prod — from 'cloudflared tunnel list' on the tunnel host>`
- **Cloudflare account tag:** `<fill: 32-char hex from Cloudflare dashboard URL or 'cloudflared account'>`
- **Cloudflare account owner email:** `<fill: login email for the CF account that owns the tunnel>`
- **Cloudflared config path on the tunnel host:** `<fill: typically /etc/cloudflared/config.yml>`
- **Credentials file path on the tunnel host:** `<fill: typically /etc/cloudflared/<UUID>.json>`
- **cert.pem (origin cert) location:** `<fill: typically ~/.cloudflared/cert.pem on the creating user's account>`
- **Cloudflare API Token for dashboard/CLI access:** `<fill: where the token is stored — e.g., '1Password: KYCai vault → CF API Token'>`

### ZeroTier / private network

- **ZeroTier network ID:** `<fill: 16-char hex, e.g., 8bd5124fd61234ab — from 'zerotier-cli listnetworks' on Alex1>`
- **Tunnel host's ZeroTier IP:** `<fill: e.g., 10.42.53.X — must be on 10.42.53.0/24 to reach Alex1's 10.42.53.183:8001>`
- **ZeroTier network admin:** `<fill: name/email of whoever can approve new members in the ZT controller>`
- **ZeroTier controller type:** `<fill: ZT Central (my.zerotier.com) | self-hosted zerotier-one controller | ztncui>`
- **Join command for a new host:** `<fill: typically 'sudo zerotier-cli join <NETWORK_ID>' + manual approval in controller UI>`

### DNS

- **Domain registrar for kycai.net:** `<fill: e.g., Namecheap, Porkbun, Cloudflare Registrar, GoDaddy>`
- **Nameservers:** `lochlan.ns.cloudflare.com`, `mia.ns.cloudflare.com` (Cloudflare-managed — verified via `dig @1.1.1.1 kycai.net NS`)
- **api.kycai.net record type:** `<fill: typically a proxied CNAME to <tunnel-uuid>.cfargotunnel.com — confirm in CF DNS dashboard>`

---

## 2. Current routing chain

```
Internet user
    ↓  TLS
https://api.kycai.net
    ↓  TLS termination at Cloudflare edge (verified: cert valid, server: cloudflare)
CF Tunnel _____  (operator: fill UUID)
    ↓  QUIC (outbound-only from the tunnel host)
Tunnel host _____  (operator: fill hostname)
    (cloudflared systemd service;
     ingress rule: api.kycai.net → http://10.42.53.183:8001)
    ↓  HTTP over ZeroTier network _____
Alex1 10.42.53.183:8001  (ZT-bound docker-proxy)
    ↓
kyc-api-v1-1:8000 (uvicorn + FastAPI)
    ↓
postgres / redis / litellm-proxy / vault  (kus-internal Docker network)
```

Origin is Alex1 `10.42.53.183:8001` — verifiable from any ZeroTier peer
via `curl -sf http://10.42.53.183:8001/api/v1/health`. No changes to
origin are expected as part of normal tunnel maintenance.

---

## 3. Emergency procedures

### 3.1 `api.kycai.net` returns 502 (from an external client)

Verify it really is 502 from a clean (non-Mihomo) client — not from
Alex1/Alex2 (Mihomo DNS hijack, see external-diagnostics.md). Then:

1. **Origin alive on Alex1?**
   ```bash
   ssh alex1 'curl -sf http://10.42.53.183:8001/api/v1/health'
   # Expected: {"status":"ok","version":"v1"}
   # If this fails, the problem is on Alex1 — see docs/dr/runbooks/api-v1-deployment.md.
   ```

2. **Reach tunnel host, confirm daemon state.**
   ```bash
   ssh _____ 'sudo systemctl status cloudflared'
   # Expected: active (running)
   # If inactive/failed: proceed to step 3.
   # If running: proceed to step 4.
   ```

3. **Daemon stopped — restart it.**
   ```bash
   ssh _____ 'sudo systemctl restart cloudflared && sleep 3 && sudo systemctl status cloudflared | head -10'
   # Expected: active (running), no errors in the first 10 log lines.
   ```
   Then wait ~30 s and re-test `api.kycai.net/api/v1/health` from an
   external client. If still 502, continue to step 4.

4. **Daemon running but tunnel not connected — check journal.**
   ```bash
   ssh _____ 'sudo journalctl -u cloudflared -n 100 --no-pager'
   # Look for: "Registered tunnel connection" (good) vs.
   #           "Failed to connect" / "edge closed" / "authentication" errors.
   ```

5. **Tunnel host → Alex1 ZT reachability.**
   ```bash
   ssh _____ 'curl -sf --max-time 5 http://10.42.53.183:8001/api/v1/health'
   # Expected: {"status":"ok","version":"v1"}
   # If this fails, the tunnel host can't reach the origin over ZT.
   # See §3.3 "ZeroTier peering broken".
   ```

6. **Ingress rule sanity.**
   ```bash
   ssh _____ 'sudo cat /etc/cloudflared/config.yml'
   # Expected: an ingress rule for api.kycai.net pointing at
   # http://10.42.53.183:8001, then a catch-all http_status:404.
   ```

7. **Cloudflare dashboard.** Log in as `_____` (see §1 above), navigate
   to Zero Trust → Networks → Tunnels → *(the tunnel UUID)* →
   Public Hostnames. Confirm `api.kycai.net` is mapped and the tunnel
   itself shows "HEALTHY". If the tunnel shows "Inactive", the daemon
   can't reach the edge — check the daemon's network egress.

### 3.2 Tunnel host is completely down

- [ ] **Access provider console:** `_____` (cloud provider dashboard, VPS control panel, hypervisor, etc.).
- [ ] **Confirm host is powered off / unreachable** (not a transient network blip — wait 5 min and retry first).
- [ ] **If recoverable** (reboot the host from provider console): bring it back, wait for cloudflared to register (check `sudo systemctl status cloudflared` post-boot).
- [ ] **If unrecoverable** (disk corruption, provider outage > 1h expected, etc.) — failover plan:
  - [ ] Provision a new host (specs: `_____` minimum RAM, `_____` cores, `_____` GB disk).
  - [ ] Install cloudflared: `_____` (package manager command or binary URL).
  - [ ] Join ZeroTier network `_____` and approve the new host in the controller.
  - [ ] Copy `cloudflared` config from backup: `_____` (where tunnel config + credentials JSON are backed up).
  - [ ] Enable + start `cloudflared.service`.
  - [ ] Verify: `api.kycai.net/api/v1/health` → 200 from an external client.

**Alternative failover — promote Alex1 as the tunnel host (only if operator-managed host is permanently lost):**

This is a significant change — Alex1's own cloudflared daemon
(`4576102d-…` / `vllm-api`) would need its config replaced with the
api.kycai.net ingress, and DNS mapping in the Cloudflare dashboard would
need to point at the `vllm-api` tunnel instead of the operator-managed
tunnel. Do **not** do this unless the operator has approved it or is
truly unreachable. Procedure sketch:

1. On Alex1, add an ingress rule to `/etc/cloudflared/config.yml`:
   ```yaml
   ingress:
     - hostname: api.kycai.net
       service: http://10.42.53.183:8001
       originRequest:
         connectTimeout: 30s
         keepAliveTimeout: 90s
     # keep or drop existing matrixx.website rule as appropriate
     - service: http_status:404
   ```
2. `sudo systemctl restart cloudflared` on Alex1.
3. In Cloudflare dashboard: change `api.kycai.net` public-hostname mapping
   from the operator's tunnel to `vllm-api` (UUID `4576102d-…`). Requires
   access to Alex1's Cloudflare account (`_____`).
4. Wait 30-60 s for edge to converge; re-test externally.

### 3.3 ZeroTier peering broken

Origin is reachable from Alex1 but not from the tunnel host.

1. **On Alex1 — confirm ZT interface is up and IP is `10.42.53.183`:**
   ```bash
   ssh alex1 'ip -4 addr show | grep -E "zt|10.42.53"'
   # Expected: at least one zt* interface with 10.42.53.183/24
   ```

2. **On tunnel host — confirm same network membership:**
   ```bash
   ssh _____ 'sudo zerotier-cli listnetworks'
   # Expected: network ID _____ shows status OK, and a 10.42.53.x IP assigned.
   ```

3. **If either side missing / UNAUTHORIZED:** rejoin in the ZeroTier
   controller. Admin access: see §1 "ZeroTier network admin".

4. **If both sides OK but no peer connectivity:**
   ```bash
   ssh _____ 'sudo zerotier-cli peers'
   # Look for Alex1's ZT node ID — should show a direct or relayed link.
   ```
   Restart `zerotier-one.service` on both hosts (`sudo systemctl restart zerotier-one`) as a first attempt before escalating.

---

## 4. Testing

### Quick check — from mobile data (bypasses Mihomo)

```bash
curl -sf https://api.kycai.net/api/v1/health
# Expected: {"status":"ok","version":"v1"}
```

See [docs/dr/runbooks/external-diagnostics.md](external-diagnostics.md) for four different ways to run an external probe when you don't have a clean client handy.

### Full smoke-test script

Run [scripts/smoke-tests/external-api-check.sh](../../../scripts/smoke-tests/external-api-check.sh) from any non-Mihomo host (phone via Termux/ssh, laptop outside the Alex1 LAN, external VPS). Covers DNS, TLS, health endpoint, OpenAPI spec, and auth enforcement in ~5 seconds.

### Origin-only check (from Alex1)

```bash
ssh alex1 'curl -sf http://10.42.53.183:8001/api/v1/health'
# Expected: {"status":"ok","version":"v1"}
# Tests only that api-v1 is alive on Alex1; does NOT test tunnel or Cloudflare path.
```

---

## 5. Cloudflare dashboard access

- **Account owner (email on file):** `_____`
- **Account tag:** `_____`
- **Login URL:** https://dash.cloudflare.com
- **Shared access with:** `_____` (other team members with dashboard access, if any — needed for emergency response when primary operator unreachable)
- **2FA method:** `_____` (authenticator app, SMS, security key)
- **2FA device / backup codes location:** `_____` (where the 2FA codes are stored so a secondary can log in)
- **Recovery email:** `_____`

> **Critical:** if only one person can log in to the Cloudflare account
> AND the tunnel host goes down, the tunnel cannot be diagnosed or
> re-mapped without that person. Either add a secondary dashboard user
> (via Cloudflare's Account Members feature) or store the 2FA credentials
> in a team-accessible vault.

---

## 6. Rollback

### If a Phase 11.6+ change breaks external routing

Before any Phase 11.6 tunnel edit:

- [ ] **Capture the current working config** on the tunnel host:
  ```bash
  ssh _____ 'sudo cp /etc/cloudflared/config.yml /etc/cloudflared/config.yml.pre-phase-11.6-backup'
  ```
  Record the backup filename and date here: `_____`
- [ ] **Capture the current Cloudflare dashboard state** (screenshot of the Public Hostnames list for the tunnel; saved at `_____`).

### Restore procedure

```bash
ssh _____ 'sudo cp /etc/cloudflared/config.yml.pre-phase-11.6-backup /etc/cloudflared/config.yml && sudo systemctl restart cloudflared'
# Verify externally: curl -sf https://api.kycai.net/api/v1/health
```

Dashboard rollback: re-apply the Public Hostnames config from the screenshot; save must match the pre-change state exactly.

### Alex1 backup for reference

Alex1's own cloudflared config is backed up at:
`/etc/cloudflared/config.yml.pre-11.5.1-backup` (400 bytes, created 2026-04-22 during Phase 11.5.1 Track 1 preflight). That file is Alex1's `api.matrixx.website` config and is **not** relevant to `api.kycai.net` rollback; kept for reference only.

---

## 7. Emergency fallback — Tailscale Funnel

If the Cloudflare tunnel is down AND fixing it is not feasible fast
(VPS unreachable, account locked, cloudflared corrupt), the stack
exposes a Tailscale Funnel on Alex1 as an alternate public hostname:

```
https://server1-alex1.tail7fb39c.ts.net/api/v1/*
```

This was provisioned during the April 2026 marathon tunnel incident
(see ambient memory references). Properties:

- Public, HTTPS, no auth beyond what api-v1 itself enforces.
- Does not depend on the cloudflared VPS or on DNS at kycai.net.
- Tied to the operator's Tailscale account; a revoked tailnet breaks
  this fallback.
- **Not a long-term substitute** for the Cloudflare tunnel — no
  custom domain, no Cloudflare WAF / DDoS / cache. Use it to buy
  hours while you fix the real tunnel.

To activate in a hurry: confirm Tailscale Funnel is enabled on Alex1
(`sudo tailscale funnel status`), point API clients at the `.ts.net`
URL, note the change in an incident log.

---

## 8. Change log

| Date | Who | What |
|---|---|---|
| 2026-04-22 | Phase 11.5.2    | Template created (most fields blank — operator to fill before travel) |
| 2026-04-24 | Marathon-end    | Added `<fill: hint>` convention to section 1 + Tailscale Funnel fallback section 7 |
| `_____`    | `_____`         | (operator: update this row after completing the `_____` / `<fill: ...>` fields above) |
