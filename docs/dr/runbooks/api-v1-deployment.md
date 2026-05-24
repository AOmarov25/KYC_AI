# Runbook: api-v1 deployment and rollback

The `api-v1` service runs the Phase 11 `/api/v1/*` REST API on Alex1
and is fronted by a Cloudflare Tunnel on an operator-managed host.
Added in Phase 11.5 (2026-04-22). Became the sole API serving surface
in Phase 11.6 (2026-04-23) when api-blue / api-green were
decommissioned. Use this runbook when any layer of the path
misbehaves.

---

## 0. Deployment state (post-Phase-11.6)

**api-v1 is the single-instance production API container.** There is
no blue/green rotation — Phase 11.6 decommissioned both legacy
containers (see [docs/dr/decommission-log.md](../decommission-log.md)
for the decision record and recovery procedure).

`api-v1` is reachable three ways:

- **On-box (Alex1):** `http://10.42.53.183:8001` (ZeroTier-bound
  docker-proxy) and via Traefik on `http://127.0.0.1/api/v1/*`
  (Docker-label provider; `PathPrefix(/api/v1)` priority 100).
- **External:** `https://api.kycai.net/api/v1/*` via a Cloudflare
  Tunnel (UUID prefix `efdcead6-…`) running on an **operator-managed
  host** (distinct from Alex1) that is a member of ZeroTier network
  `10.42.53.0/24`. That host's cloudflared daemon holds the ingress
  rule `api.kycai.net → http://10.42.53.183:8001`. Full bus-factor
  doc at [docs/dr/runbooks/tunnel-infrastructure.md](tunnel-infrastructure.md).

**Service inventory snapshot at Phase 11.6 close:**

- 24 running services on Alex1 (postgres, redis, api-v1, telegram-bot,
  traefik, grafana, prometheus + exporters, litellm-proxy, vllm
  reasoning/coder, readerlm, searxng, valkey, vault, alertmanager,
  backup-cron, eval-cron, pushgateway).
- 7 APScheduler jobs (unchanged from Phase 9).
- Alembic head: `0012_user_api_keys`.
- **No api-blue or api-green containers** (removed in Phase 11.6).

Alex1 itself runs a *separate*, unrelated cloudflared systemd service
(tunnel `4576102d-937e-4c04-a84b-8690127293a4`, config at
`/etc/cloudflared/config.yml`). Its ingress points at a dead
`api.matrixx.website → http://127.0.0.1:8000` target and is not part of
the api-v1 routing path. **Don't read that daemon's logs or config
when debugging api-v1** — the relevant cloudflared is on the
operator-managed host, which Alex1 does not have SSH access to from
this repo's credentials.

External smoke verification (`curl https://api.kycai.net/api/v1/health`
from a non-Mihomo client) is an operator-side check, not an on-box
one; Alex1 and Alex2 are both Mihomo-DNS-hijacked and will see a false
negative (see §3.2.5 and
[docs/dr/runbooks/external-diagnostics.md](external-diagnostics.md)).

---

## 1. Topology

```
Internet user
    ↓  TLS
https://api.kycai.net
    ↓  TLS termination at Cloudflare edge
CF Tunnel efdcead6-…  (UUID prefix — full UUID known to operator)
    ↓  QUIC (outbound-only from the operator-managed host)
operator-managed cloudflared host
    (runs cloudflared systemd service;
     ingress rule: api.kycai.net → http://10.42.53.183:8001;
     member of ZeroTier network 10.42.53.0/24)
    ↓  HTTP over ZeroTier
Alex1 10.42.53.183:8001  (ZT-bound docker-proxy)
    ↓
kyc-api-v1-1:8000 (uvicorn + FastAPI, Phase 11 code)
    ↓
postgres / redis / litellm-proxy / vault (kus-internal Docker network)
```

The tunnel is outbound-initiated from the operator-managed host to
Cloudflare's edge, so that host never exposes an inbound public port
either. Alex1 does not expose any inbound public port at all — the
ZeroTier `10.42.53.183:8001` binding is only reachable from ZeroTier
peers on the `10.42.53.0/24` network.

### Adjacent but unrelated: Alex1's own cloudflared daemon

Alex1 runs a separate cloudflared systemd service for tunnel
`4576102d-937e-4c04-a84b-8690127293a4`. This is **not** the tunnel
serving api.kycai.net. Its ingress points at a dead
`api.matrixx.website → http://127.0.0.1:8000` target. If a debug step
tells you to inspect "the cloudflared daemon", it means the
operator-managed host's daemon, **not** Alex1's.

Rendered elsewhere:

- `docs/ops/phase-11.5-autonomous-brief.md` §Goal — prose version
- `logs/phase-11.5-infra-recon.md` — reconnaissance notes that drove the
  topology choice (pre-dates the tunnel-identity correction; read with
  that caveat)

---

## 2. Health checks

Layered from nearest to farthest.

```bash
# 1. Container reports healthy (internal /health/ready probe)
docker inspect kyc-api-v1-1 --format '{{.State.Health.Status}}'
# expect: healthy

# 2. Host can reach the ZT-bound port (sanity — rules out docker-proxy break)
curl -sf http://10.42.53.183:8001/api/v1/health
# expect: {"status":"ok","version":"v1"}

# 3. Traefik :80 secondary path (internal clients)
curl -sf http://127.0.0.1/api/v1/health
# expect: same body

# 4. External via CF Tunnel (the real user-facing path).
#    Must be run from a NON-Mihomo client (mobile data, another laptop,
#    outside VPS). From Alex1 or Alex2 this is a false negative — see
#    §3.2.5.
curl -sf https://api.kycai.net/api/v1/health
# expect: same body — 5xx means tunnel/operator-host/ZT/routing issue,
# not app (since §1 and §2 are on-box paths that don't touch the tunnel).
```

---

## 3. Common failure modes

### 3.1 Container refuses to become healthy — tiktoken import hangs

**Symptoms**

- `docker inspect` shows `health=starting` for > 60 seconds, then
  `unhealthy`.
- `docker logs kyc-api-v1-1` stops somewhere inside vault/chunker
  import; no `Application startup complete` line.

**Cause**

The Mihomo proxy on the host DNS-sinkholes arbitrary public domains to
fake-IP `198.18.0.x`. `tiktoken` fetches a BPE blob from
`openaipublic.blob.core.windows.net` at module-load time; the
connection hangs on the sinkhole address.

**Fix**

Verify the DNS override is effective:

```bash
docker inspect kyc-api-v1-1 --format '{{.HostConfig.Dns}}'
# expect: [1.1.1.1 8.8.8.8]
```

If missing, the compose service definition was modified incorrectly.
Restore the `dns:` block in `docker-compose.yml` and
`docker compose up -d --force-recreate api-v1`.

If present but hang persists: the host firewall or ZeroTier may be
intercepting outbound :443. Run a probe from inside the container:

```bash
docker exec kyc-api-v1-1 python3 -c "
import urllib.request
r = urllib.request.urlopen('https://openaipublic.blob.core.windows.net/encodings/cl100k_base.tiktoken', timeout=5)
print(r.status, len(r.read()))
"
```

Expect `200` + ~1.7 MB. Anything else → escalate to host networking.

### 3.2 External 5xx but local 200

Local `curl http://10.42.53.183:8001/api/v1/health` works; external
`curl https://api.kycai.net/api/v1/health` fails (from a client that is
**not** on the Mihomo-proxied network — Alex1 and Alex2 cannot test
this path, see §3.2.5).

The relevant cloudflared daemon is on the **operator-managed host**,
not Alex1. Most of the debug steps below require operator SSH / ops
access to that host; Alex1 cannot observe or restart it directly.

Check, in order:

1. **ZeroTier reachability from the operator-managed host to Alex1.**
   This is the only step Alex1 can verify from its own side — if the
   operator host can't curl `http://10.42.53.183:8001/api/v1/health`
   and get a 200 over ZeroTier, the tunnel has nothing healthy to
   forward to. Operator runs from their host:
   ```bash
   curl -sf http://10.42.53.183:8001/api/v1/health
   # expect: {"status":"ok","version":"v1"}
   ```
   If this fails, check ZeroTier peer state on both sides
   (`sudo zerotier-cli peers` on each host) and confirm both are
   members of the same network.

2. **Cloudflared daemon on the operator-managed host.** Operator runs:
   ```bash
   sudo systemctl status cloudflared
   # If down: sudo systemctl restart cloudflared
   sudo journalctl -u cloudflared -n 50 --no-pager
   # Look for "Registered tunnel connection" lines — 4 redundant connIndexes is normal.
   ```

3. **Tunnel daemon metrics (operator-managed host).** Default
   metrics endpoint is `:20241` on localhost of whichever host the
   daemon runs on. Operator runs on that host:
   ```bash
   curl -sf http://127.0.0.1:20241/metrics | grep -E "build_info|cloudflared_tunnel_active_streams|cloudflared_tunnel_server_locations"
   # If :20241 doesn't respond: the daemon isn't running on this host.
   ```

4. **Tunnel ingress config (operator-managed host).** Operator runs:
   ```bash
   sudo cat /etc/cloudflared/config.yml
   # expect: ingress rule mapping api.kycai.net → http://10.42.53.183:8001
   # (tunnel UUID prefix efdcead6-…)
   ```

5. **Public hostname mapping in the Cloudflare dashboard.** Zero Trust
   → Networks → Tunnels → *(tunnel `efdcead6-…`)* → Public Hostnames.
   The `api.kycai.net` entry must exist and match the ingress rule
   above. DNS for `api.kycai.net` should be a CNAME (proxied) to
   `<tunnel-uuid>.cfargotunnel.com`.

6. **Cloudflare edge issue.** Check the CF status dashboard
   (https://www.cloudflarestatus.com/).

> **Don't debug Alex1's cloudflared daemon for this path.** Alex1 runs a
> separate, unrelated cloudflared daemon for tunnel
> `4576102d-937e-4c04-a84b-8690127293a4` (config
> `/etc/cloudflared/config.yml`, ingress points at dead
> `api.matrixx.website`). Reading its `journalctl` or `config.yml` will
> tell you nothing about api.kycai.net — wrong tunnel, wrong host.

### 3.2.5 Why you cannot test `api.kycai.net` from Alex1 / Alex2

Both hosts route DNS through Mihomo, which returns fake-IP `198.18.0.x`
for every public hostname. Even explicit `dig @1.1.1.1 api.kycai.net`
gets sinkholed. Any `curl https://api.kycai.net/...` from Alex1 or
Alex2 goes through the local Mihomo proxy, **not** the real Cloudflare
edge — so a 502 or timeout observed here is a false negative about
tunnel health. Use a mobile-data client, a non-Mihomo laptop, or an
outside VPS to validate end-to-end externally. The operator-managed
cloudflared host is also on ZeroTier but may or may not be
Mihomo-hijacked — check from a client you know is clean.

### 3.3 401 on all requests (even with valid API key)

Phase 11 auth flow has two layers: static bearer token (dev/CI only) and
JWT-backed user-scoped API keys. Debug with:

```bash
# Inside the container, inspect the request context
docker logs --tail 200 kyc-api-v1-1 | grep -E "auth|401|unauthorized"
```

Common causes:

- `API_AUTH_MODE=jwt` but client sending a legacy `STATIC_TOKEN` → 401
  by design; client must mint a JWT or use a v1 API key.
- API key was revoked or belongs to a different user than the request
  is scoped to.
- Clock skew on the JWT (>5 min difference from NTP).

### 3.4 Traefik :80 path returns 404 for /api/v1

Docker-label routing depends on Traefik picking up the container labels.
If Traefik was recreated without the Docker socket mount, or the labels
were edited off the `api-v1` service, this breaks.

```bash
docker inspect kyc-api-v1-1 --format '{{json .Config.Labels}}' \
  | python3 -m json.tool | grep traefik
# expect: traefik.enable=true and the router/service labels for api-v1
```

The direct ZT path (`10.42.53.183:8001`) is independent of Traefik, so
external users are unaffected; only secondary/internal consumers see
the 404.

---

## 4. Rollback

**api-v1 is the only API container after Phase 11.6.** Blue/green were
decommissioned (see [docs/dr/decommission-log.md](../decommission-log.md));
there is no hot-standby to flip to. Rollback of api-v1 means stopping
the container; because `api.kycai.net` routes through the
operator-managed cloudflared host to `10.42.53.183:8001`, stopping the
container causes the tunnel to return 502 for `api.kycai.net/api/v1/*`
until it is resumed. This does **not** affect the Telegram bot
(separate container, separate code path).

### 4.1 Soft rollback (temporary)

```bash
docker compose stop api-v1
# External users see 502 on api.kycai.net until resumed.
docker compose start api-v1
```

### 4.2 Hard rollback (revert Phase 11.5 entirely)

Revert the commits in reverse order (safest first). Phase 11.5 SHAs
in `logs/phase-11.5-complete.md`; Phase 11.6 SHAs in
`logs/phase-11.6-complete.md`. Note that Phase 11.6 decommissioned
blue/green — a true "back to pre-Phase-11.5 state" rollback would need
to also revert Phase 11.6 and then fix the tiktoken / Mihomo DNS bug
that broke blue/green in the first place. A full rollback is rarely
what you want; the more common case is just stopping api-v1 (§4.1
above).

```bash
cd /opt/kyc
# 1. Tear down the service
docker compose stop api-v1
docker compose rm -f api-v1

# 2. Revert code in reverse order (stop before going back past commits
#    that touch shared files if you want a partial rollback).
git revert --no-commit <commit-7-sha>  # closure doc only
git revert --no-commit <commit-6-sha>  # smoke test script
git revert --no-commit <commit-5-sha>  # alerts
git revert --no-commit <commit-4-sha>  # this runbook
git revert --no-commit <commit-3-sha>  # Traefik docs
git revert --no-commit <commit-2-sha>  # api-v1 compose service
git revert --no-commit <commit-1-sha>  # Traefik v2.11 bump (only if needed)
git commit -m "revert: Phase 11.5"

# 3. Recreate Traefik if v2.10 is desired again (not recommended).
docker compose up -d traefik
```

Operator also needs to remove the `api.kycai.net` public hostname from
the operator-managed host's CF Tunnel config (`/etc/cloudflared/config.yml`
on that host) and from the Cloudflare dashboard mapping, or the tunnel
will keep trying to reach a non-existent service. The tunnel UUID in
question is the one with UUID prefix `efdcead6-…` — **not** Alex1's
`4576102d-…` tunnel.

### 4.3 Database rollback

**Not needed.** Phase 11.5 adds no migrations; alembic head is
unchanged at `0012_user_api_keys` (the Phase 11 migration that landed
before the phase began). DB state is untouched.

If you still want to restore the pre-phase snapshot:

```bash
ls -lt /opt/kyc/logs/backups/postgres/pre-rebuild/ | head
# The Phase 11.5 snapshot is tagged *-f777684.dump
bash /opt/kyc/scripts/restore_postgres.sh \
  /opt/kyc/logs/backups/postgres/pre-rebuild/kycai-pre-rebuild-20260422-214357-f777684.dump
```

---

## 5. Deploying api-v1 updates

Since blue/green was decommissioned in Phase 11.6, api-v1 is a
**single-instance** service. Updating it means a brief downtime
window (typically 30-60 s) during which `api.kycai.net` returns 502
from Cloudflare edge. For updates that can tolerate this:

```bash
# 1. Pre-rebuild snapshot (always — this flow covers the DB safety net
#    even though api-v1 image updates usually don't touch the DB).
bash /opt/kyc/scripts/pre_rebuild_snapshot.sh pre-api-v1-update

# 2. Build the new image locally from the current source tree.
docker compose build api-v1

# 3. Recreate with the fresh image. `--force-recreate` is important
#    because of the bind-mount inode trap (CLAUDE.md §5) — a plain
#    restart keeps old code on any bind-mounted path.
docker compose up -d --force-recreate api-v1
sleep 30

# 4. Verify health, three layers:
docker inspect kyc-api-v1-1 --format '{{.State.Health.Status}}'
# expect: healthy

curl -sf http://10.42.53.183:8001/api/v1/health
# expect: {"status":"ok","version":"v1"}

# 5. External smoke from a non-Mihomo client (phone on mobile data
#    or laptop off-network) — see docs/dr/runbooks/external-diagnostics.md
curl -sf https://api.kycai.net/api/v1/health
# expect: same body

# 6. If external fails but on-box works, the tunnel or operator-managed
#    cloudflared host may need attention — see tunnel-infrastructure.md
#    §3 Emergency procedures. Origin is already proven healthy by step 4.

# 7. If health fails → restore snapshot, investigate logs
docker logs --tail 100 kyc-api-v1-1
# Roll back by checking out the previous image tag or reverting the
# code commits that drove the update, then `docker compose build api-v1
# && docker compose up -d --force-recreate api-v1`.
```

**Downtime expected:** 30-60 s during the recreate. Clients should
retry; most HTTP clients handle this transparently with idempotent
requests.

For **zero-downtime** updates in the future (estimated Phase 13+ when
scale demands it), revive a blue/green pattern from scratch — the old
`api-blue` / `api-green` image is stale (6+ months old if ever revived
naïvely) and the tiktoken/Mihomo DNS bug that broke it has not been
fixed in those services. See the Phase 11.5 closure §7.2
(`api-v1-vs-blue/green` architectural question) for the design
space.

---

## 6. Known dead paths (don't re-enable without planning)

These live under `/api/*` **other than** `/api/v1/*` and are intentionally
dormant as of Phase 11.6:

- `/api/referrals/*` — pre-existing router, never wired to a frontend.
- `/api/billing/webhooks/usdt` — USDT payment webhook, disabled
  (`PAYMENTS_USDT_ENABLED=false`). Wired in Phase 12.
- `/api/zeroclaw/*` — enterprise surface, not exposed via api.kycai.net.

All of the above are still included in the api-v1 image (they're
mounted on the same FastAPI app) but are not reachable via the tunnel
because the tunnel only forwards `/api/v1` (operator-configured).
