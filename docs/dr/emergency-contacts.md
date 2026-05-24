# Emergency Contacts + Escalation — KYCai Infrastructure

> **Bus-factor mitigation — Phase 11.5.2 (2026-04-22).** Fields below
> marked `_____` must be filled in by the primary operator before
> departure. Until they are filled, nobody else on the team can reach
> anybody in an outage. Treat this file as **sensitive** — do not paste
> phone numbers or credential references into public issue trackers.

---

## 1. Primary operator

- **Name:** `_____`
- **Primary contact method:** `_____` (Telegram / Signal / phone / email — pick the channel the operator actually checks)
- **Primary contact value:** `_____`
- **Alternate contact method (for when primary is silent):** `_____`
- **Alternate contact value:** `_____`
- **Timezone:** `_____`
- **Expected response time during normal hours:** `_____`
- **Expected response time during travel window** (2026-04-23 onward): `_____`
- **Sleep / no-contact hours:** `_____`
- **Hard limits** (e.g. "no calls after 23:00 local unless P0"): `_____`

---

## 2. Secondary access (to be filled when a secondary is designated)

> Today there is **no secondary**. This is the bus-factor-1 problem
> Phase 11.5.2 is meant to surface. Fill this section as soon as
> someone is designated. The secondary needs, at minimum: SSH access
> to the tunnel host, Cloudflare dashboard access, and the knowledge
> base in `docs/dr/runbooks/tunnel-infrastructure.md`.

- **Name:** `_____`
- **Contact method:** `_____`
- **Contact value:** `_____`
- **Timezone:** `_____`
- **Access granted:**
  - [ ] Alex1 SSH key installed
  - [ ] Tunnel-host SSH key installed
  - [ ] Cloudflare dashboard user / API token
  - [ ] ZeroTier network controller admin
  - [ ] Access to the vault / password manager holding infra secrets
- **Last verified working** (secondary confirmed they can log in everywhere): `_____`

---

## 3. Service providers

### 3.1 Cloudflare

- **Account owner email:** `_____`
- **Account tag:** `_____`
- **Plan / billing owner:** `_____`
- **Support URL:** https://dash.cloudflare.com/support (logged-in session required)
- **Phone / priority support:** `_____` (Pro plan and above have priority; note the tier and any case-opening process)
- **Status page to watch:** https://www.cloudflarestatus.com/

### 3.2 ZeroTier

- **Controller type:** `_____` (ZT Central / self-hosted / my.zerotier.com)
- **Network ID:** `_____`
- **Network admin account:** `_____`
- **Support URL:** https://my.zerotier.com/ (Central) or `_____` (self-hosted)
- **Status page to watch:** `_____`

### 3.3 VPS / cloud provider hosting the tunnel host

- **Provider:** `_____`
- **Account email:** `_____`
- **Account billing owner:** `_____`
- **Login URL:** `_____`
- **2FA method:** `_____`
- **Support URL / ticket channel:** `_____`
- **Support SLA:** `_____`

### 3.4 Domain registrar (kycai.net)

- **Registrar:** `_____` (nameservers are Cloudflare's — `lochlan.ns.cloudflare.com`, `mia.ns.cloudflare.com` — but the domain itself is registered somewhere)
- **Account email:** `_____`
- **Renewal date:** `_____`
- **Auto-renew enabled:** `_____` (yes/no — if no, set a reminder 30 days before the renewal date)
- **Support URL:** `_____`

### 3.5 GitHub (repo hosting)

- **Repo URL:** `_____`
- **Org / account owner:** `_____`
- **Admins:** `_____`
- **Support URL:** https://support.github.com/

---

## 4. Escalation

### 4.1 Normal path

1. **Automated alerts** fire to Telegram / Grafana notifications (current channel: `_____`).
2. **Check Grafana:** `http://alex1:3000` (internal) — dashboards for bot, api-v1, LLM backends, DB. Admin login: see the operator's secrets vault under `_____`.
3. **Check runbooks in** [docs/dr/runbooks/](runbooks/) — especially:
   - [api-v1-deployment.md](runbooks/api-v1-deployment.md) — api-v1 container on Alex1
   - [tunnel-infrastructure.md](runbooks/tunnel-infrastructure.md) — api.kycai.net path
   - [external-diagnostics.md](runbooks/external-diagnostics.md) — how to probe from outside
   - [db-corruption.md](runbooks/db-corruption.md), [db-restore.md](runbooks/db-restore.md) — Postgres
   - [full-alex1-loss.md](runbooks/full-alex1-loss.md) — worst case
4. **Run the external smoke test** from a clean client: `bash scripts/smoke-tests/external-api-check.sh`.

### 4.2 If operator unreachable AND production down

Operator to fill this escalation tree — it must exist **before** it is
needed. Template:

- [ ] **Wait `_____` minutes** for operator response (reasonable silence window for their travel timezone).
- [ ] **Try operator's alternate contact** (see §1).
- [ ] **Try the secondary** (see §2 — if designated).
- [ ] **If still no human response** and the outage is affecting paying users / data integrity / uptime SLA:
  - [ ] Decision-maker authorized to act unilaterally: `_____`
  - [ ] Scope of authority (what they're allowed to do without explicit operator approval): `_____`
  - [ ] Specific actions authorized (e.g. "restart any service on Alex1", "promote Alex1's cloudflared as api.kycai.net host per tunnel-infrastructure.md §3.2 alternative failover"): `_____`
- [ ] **If there is no authorized decision-maker and the operator can't be reached:** stop the bleeding only (`docker compose stop` the misbehaving container; do NOT destroy state) and wait for the operator to return. Document every action taken in `logs/incident-<date>.md`.

### 4.3 Data-loss / security events

For anything that looks like a data breach, accidental secret commit,
or compromised credential:

1. **Rotate immediately** — do not wait for escalation. Rotating a
   leaked key cannot make the incident worse.
2. **Revoke compromised API tokens** (Cloudflare, GitHub, VPS provider).
3. **Document** in `logs/security-incident-<date>.md` — what was exposed,
   when, how discovered, what was rotated.
4. **Notify operator** when they return; do not wait for them to approve
   rotations for a live compromise.

Contact chain for compliance-impacting events: `_____`

---

## 5. Status during operator travel (2026-04-23 onward)

- **Operator departing:** 2026-04-23 (exact time `_____`)
- **Expected return:** `_____`
- **Limited-connectivity windows during travel:** `_____` (e.g. flight windows, remote areas with no signal)
- **Primary backup contact during travel:** `_____` (who on the team covers for the operator while they're away — may be the same as §2 secondary or may be different)
- **Known upcoming events requiring manual intervention during travel:**
  - [ ] `_____`

---

## 6. Change log

| Date | Who | What |
|---|---|---|
| 2026-04-22 | Phase 11.5.2 | Template created (most fields blank — operator to fill before travel) |
| `_____`    | `_____`      | (operator: update this row after completing the `_____` fields above) |
