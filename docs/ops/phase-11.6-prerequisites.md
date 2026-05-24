# Phase 11.6 — Prerequisites

Starting state: end of Phase 11.5 (commit `013f641` + amendment). The
on-box `api-v1` service is healthy on `10.42.53.183:8001`. The
cloudflared tunnel on Alex1 is alive but its ingress points at a dead
hostname (`api.matrixx.website` → `http://127.0.0.1:8000`). No external
path reaches `api-v1` yet.

This document is a checklist for the Phase 11.6 workshop. **Nothing here
is authorized to execute until the workshop runs.** The goal is to land
every box below with explicit, documented choices.

---

## 1. Architectural decisions pending

These three decisions interact — resolve them together, not in isolation.

### 1.1 Brand hostname

- [ ] Pick the public hostname for the Phase 11 REST API:
  - [ ] `api.kycai.net` — matches existing brand docs and the hostname
        used in Phase 11.5 planning materials. Zone is already
        Cloudflare-managed (`kyree.ns.cloudflare.com / mia.ns.cloudflare.com`),
        but has no A/CNAME or public-hostname mapping for this tunnel.
  - [ ] `api.matrixx.website` — already in the tunnel config, already
        resolves to Cloudflare anycast (`104.21.68.90 / 172.67.192.185`).
        Lower friction to bring up, but off-brand.
  - [ ] **Both** (a dashboard mapping per hostname, one ingress rule
        per hostname in config.yml). Useful during a brand transition.
  - [ ] A different domain entirely.
- [ ] Record the decision + rationale in the Phase 11.6 closure report.

### 1.2 api-v1 as a permanent service, or merge into blue/green

- [ ] **Keep api-v1 as a standalone service.** Clean separation of public
      API surface from the internal bot-facing blue/green rotation.
      Cost: two code paths, two compose entries, duplicate DNS override,
      duplicate healthcheck cadence.
- [ ] **Merge api-v1 into blue/green.** Single image, single compose
      block, zero-downtime deployment covers the public API too.
      Cost: requires first fixing the tiktoken/Mihomo DNS bug in
      blue/green (apply the same `dns: [1.1.1.1, 8.8.8.8]` override)
      and collapsing the port / binding story so the tunnel can
      target the active colour without a flip-flop.
- [ ] Decision drives §1.3 below — if merging, blue/green must be
      fixed; if keeping separate, blue/green can still be stopped or
      decommissioned cleanly.

### 1.3 Blue/green disposition

At Phase 11.5 close `kyc-api-blue-1` and `kyc-api-green-1` each had
**109+ restarts** in ~4 hours from the tiktoken/Mihomo BPE-fetch hang
in [src/kycai/vault/chunker.py:30](../../src/kycai/vault/chunker.py).
Pick one:

- [ ] **Repair** — add `dns: [1.1.1.1, 8.8.8.8]` to `api-blue` and
      `api-green` in `docker-compose.yml`. Run
      `docker compose up -d --force-recreate api-blue api-green`.
      Verify they reach healthy. Required path if §1.2 resolves to
      "merge into blue/green".
- [ ] **Stop cleanly** — `docker compose stop api-blue api-green`.
      Restart loop stops, logs go quiet. Compose definitions remain so
      the containers can be brought back quickly. Good middle-ground
      if the decision on §1.2 is deferred.
- [ ] **Decommission** — remove the `api-blue` and `api-green` service
      blocks and their Traefik config from `docker-compose.yml` and
      `traefik/dynamic/*`. Irreversible without a follow-up feature
      commit. Only do this if §1.2 resolves to "keep api-v1
      standalone and we don't need blue/green for anything anymore".

### 1.4 Origin target shape

Once §1.1 and §1.2 are picked:

- [ ] Tunnel ingress origin URL:
  - [ ] `http://10.42.53.183:8001` — current api-v1 ZT binding;
        works as-is.
  - [ ] `http://localhost:8001` — requires adding a `127.0.0.1:8001`
        or `0.0.0.0:8001` binding to the compose service. Slightly
        simpler config, but risks exposing the port on a second
        interface if done carelessly.
  - [ ] `http://<container-name>:<port>` using the cloudflared
        network membership — requires wiring the `kyc-api-v1-1`
        container into a network the daemon is on, or running
        cloudflared inside the docker network.
- [ ] Decision informs the tunnel config edit in §2.

---

## 2. File / config changes (execute after §1 decisions)

- [ ] **`/etc/cloudflared/config.yml`** — rewrite the `ingress:` block.
      Replace or supplement the existing `api.matrixx.website →
      http://127.0.0.1:8000` rule per §1.1 and §1.4 decisions. Keep
      the final `- service: http_status:404` catch-all.
- [ ] **`sudo systemctl reload cloudflared`** — or `restart` if reload
      is unsupported by the installed version. Confirm tunnel picks up
      the new ingress (journalctl should log "ICMP proxy will use …"
      / "Starting tunnel" lines without errors).
- [ ] **`docker-compose.yml`** — after external routing is verified,
      update the api-v1 comment to drop the "on-box-only" qualifier
      and record the final hostname.
- [ ] **`docs/dr/runbooks/api-v1-deployment.md`** — rewrite §0 banner
      and §1 topology diagram to reflect the live state; delete the
      "not applicable until Phase 11.6" caveats from §3.2 / §4.
- [ ] If §1.3 is "repair" or "decommission":
      **`docker-compose.yml`** — edit the `api-blue` / `api-green`
      service blocks accordingly. `docker compose up -d
      --force-recreate api-blue api-green` (repair) or rebuild compose
      with blocks removed (decommission).

---

## 3. Operator-only actions (Cloudflare Dashboard)

These cannot be scripted from Alex1 — they're clicks in the Cloudflare
Zero Trust UI, and the account credentials live with the operator.

- [ ] **Log in to Cloudflare Zero Trust** for the account that owns
      tunnel `4576102d-937e-4c04-a84b-8690127293a4`.
- [ ] **Navigate to** Networks → Tunnels → *(tunnel `4576102d-…`)* →
      Public Hostnames.
- [ ] **Add the public hostname** chosen in §1.1.
      Subdomain = `api` (or as decided).
      Domain = `kycai.net` (or `matrixx.website`, or the chosen zone).
      Path = empty (catches `/api/v1/*` and everything else under it).
      Service = `HTTP` + `10.42.53.183:8001` (or whatever §1.4 chose).
      Additional application settings → Origin Server Name (SNI) =
      leave blank unless the backend requires TLS.
      HTTP Settings → HTTP Host Header = the chosen hostname
      (mirrors the `originRequest.httpHostHeader` in config.yml).
- [ ] **Save** and wait ~10 seconds for the edge to propagate.
- [ ] **If the zone is new to this tunnel (e.g. `kycai.net`)** —
      Cloudflare will prompt to create a CNAME record on the zone
      pointing to the tunnel's `<uuid>.cfargotunnel.com`. Accept.
      Confirm by resolving from a non-Mihomo client:
      `dig <hostname> +short` should show a Cloudflare anycast IP.

---

## 4. External smoke test verification

Perform from a **non-Mihomo client** (mobile data, laptop outside the
Alex1 LAN, colleague's machine, outside VPS).

- [ ] **Health endpoint**
      ```bash
      curl -sf -w "\n%{http_code}\n" https://<chosen-hostname>/api/v1/health
      # expect body: {"status":"ok","version":"v1"}
      # expect code: 200
      ```
- [ ] **OpenAPI spec**
      ```bash
      curl -sf https://<chosen-hostname>/api/v1/openapi.json | jq '.paths | keys | length'
      # expect: 17
      ```
- [ ] **Auth enforcement**
      ```bash
      curl -s -o /dev/null -w "%{http_code}\n" https://<chosen-hostname>/api/v1/me
      # expect: 401

      curl -s -H 'Authorization: Bearer <valid-v1-key>' \
        https://<chosen-hostname>/api/v1/me | jq .
      # expect: 200 with user JSON
      ```
- [ ] **TLS cert chain**
      ```bash
      curl -sI https://<chosen-hostname>/api/v1/health 2>&1 | head -5
      openssl s_client -connect <chosen-hostname>:443 -servername <chosen-hostname> \
        < /dev/null 2>&1 | grep -E "subject=|issuer=|verify return"
      # expect: issuer is "Cloudflare Origin CA" or "Cloudflare Universal CA"
      #         (depending on the zone's edge cert config)
      #         SAN includes the chosen hostname
      ```
- [ ] **Latency sanity** — repeat the health check 10 times; median
      should be < 500ms round-trip from the test client's location to
      an Alex1 Cloudflare PoP (`dme01 / dme05`).

---

## 5. Runbook / closure rewrite (after §4 passes)

- [ ] Rewrite [docs/dr/runbooks/api-v1-deployment.md](../dr/runbooks/api-v1-deployment.md) §0
      banner: flip it from "internal-only" to "live at `<chosen-hostname>`"
      with the concrete wiring details.
- [ ] Rewrite §1 topology diagram to replace "intended" with "actual",
      incorporating the final hostname and origin URL.
- [ ] Remove the "not applicable until Phase 11.6 lands" caveat blocks
      from §3.2, §3.2.5, §4 intro, §4.1, §4.2.
- [ ] Update the api-v1 comment in `docker-compose.yml` to drop the
      "on-box-only" qualifier and link to the Phase 11.6 closure
      report.
- [ ] Write `logs/phase-11.6-complete.md` — honest closure report
      (follow the Phase 11.5 structure, including the Status section).
- [ ] Save a `project_phase_11_6_closure` memory entry and an updated
      index line in `MEMORY.md`.

---

## 6. Out of scope for Phase 11.6

These belong to Phase 12 and should **not** be pulled in:

- Landing page at `kycai.net` root (or equivalent brand root) with a
  signup flow.
- Payment integration (USDT webhook, billing provider, plan tier sync).
- Beta customer onboarding (invite flow, rate-limit tier assignment,
  admin dashboard).
- User-facing docs for the public API (consumer-oriented, not the
  internal runbook).

If any of these creep in during the workshop, defer them explicitly.

---

## 7. Non-negotiables

- Do **not** push to `master` from a workshop before §4 passes.
- Do **not** skip the blue/green §1.3 decision — leaving the crash loop
  indefinite is a third implicit option that's worse than any of the
  explicit three.
- Do **not** claim the phase is closed in `MEMORY.md` or closure report
  until the external smoke test in §4 has actually passed. This repeats
  the Phase 11.5 mistake and isn't acceptable twice.
