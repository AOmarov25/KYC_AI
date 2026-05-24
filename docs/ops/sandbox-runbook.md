# Sandbox Runbook

Operational reference for the `/code` coder sandbox. Product overview:
[`docs/product/sandbox.md`](../product/sandbox.md).

## 1. Bootstrap a fresh host (one-time, Alex1)

```bash
# 1. Build the sandbox image
cd /opt/kyc
docker build -f deployment/sandbox/Dockerfile \
    -t kyc-sandbox:latest deployment/sandbox/

# 2. Create shared docker volumes + isolated egress bridge
docker volume create kyc-sandbox-pip
docker volume create kyc-sandbox-apt
docker volume create kyc-sandbox-npm
docker network create --driver bridge \
    --subnet 172.31.100.0/24 \
    --opt com.docker.network.bridge.enable_icc=false \
    sandbox-egress

# 3. Load AppArmor profile + install iptables rules (needs sudo)
sudo /opt/kyc/deployment/sandbox/bootstrap_host.sh

# 4. Validate
docker run --rm --network sandbox-egress \
    --security-opt seccomp=/opt/kyc/deployment/sandbox/seccomp.json \
    --security-opt apparmor=kyc-sandbox \
    --cap-drop=ALL \
    kyc-sandbox:latest sh -c 'python3 -c "import sys; print(sys.version)"'
```

## 2. userns-remap — **deferred** maintenance window

The original P6 plan included enabling Docker daemon `userns-remap` so uid 0
inside any sandbox remaps to a non-zero uid on the host. This was NOT applied
because it has two high-risk side effects on the rest of the stack:

1. **Existing container volumes break**. `kyc_pg_data` files stay at
   uid 999/postgres; after userns-remap Docker starts mapping uid 999 to
   100999, which doesn't match on-disk ownership → Postgres cannot read
   its own data directory.
2. **Full-stack downtime** (~15 min) is required for
   `systemctl restart docker` + re-migrating volumes.

### When to enable

When the bot graduates from internal canary to public access. Schedule
a 1-hour maintenance window.

### Enabling procedure

```bash
# 1. Snapshot postgres
/opt/kyc/scripts/pre_rebuild_snapshot.sh  # no services arg = snapshot only

# 2. Stop everything
cd /opt/kyc
docker compose down

# 3. Enable userns-remap
sudo jq '. + {"userns-remap": "default"}' /etc/docker/daemon.json \
    | sudo tee /etc/docker/daemon.json.new
sudo mv /etc/docker/daemon.json.new /etc/docker/daemon.json

# 4. Reload docker
sudo systemctl restart docker

# 5. Migrate existing volumes to dockremap ownership
#    (only needed for volumes whose on-disk files are uid-sensitive —
#     i.e. kyc_pg_data, kyc_redis_data)
REMAP_UID=$(id -u dockremap)
for vol in kyc_pg_data kyc_redis_data; do
    docker run --rm -v "$vol:/d" alpine sh -c "chown -R $REMAP_UID:$REMAP_UID /d"
done

# 6. Bring the stack back
docker compose up -d

# 7. Tail logs until all 19 services healthy
watch 'docker compose ps | grep -E "unhealthy|Restarting"'
```

### Rollback (if step 6 fails)

```bash
docker compose down
sudo jq 'del(.["userns-remap"])' /etc/docker/daemon.json.bak > /etc/docker/daemon.json
sudo systemctl restart docker
# Restore from scripts/pre_rebuild_snapshot.sh latest snapshot if data corrupted
```

## 3. Monitoring & Alerts

Prometheus metrics (see
[`src/kycai/sandbox/metrics.py`](../../src/kycai/sandbox/metrics.py)):

- `kycai_sandbox_sessions_started_total{tier}` — growth curve
- `kycai_sandbox_exec_duration_ms{tier, outcome}` — p95 latency + error rate
- `kycai_sandbox_quota_blocked_total{tier}` — throttled users
- `kycai_sandbox_oom_total` — OOM kills (alert when > 0 in 5 min)
- `kycai_sandbox_escape_attempt_total{vector}` — immediate page
- `kycai_sandbox_concurrent` — pressure on the concurrency cap

### Alert rules (add to `grafana/alerts/sandbox.yml`)

```yaml
- alert: SandboxEscapeAttempt
  expr: increase(kycai_sandbox_escape_attempt_total[5m]) > 0
  for: 0m
  labels: {severity: page}

- alert: SandboxOOMSurge
  expr: rate(kycai_sandbox_oom_total[5m]) > 0.1
  for: 2m
  labels: {severity: warning}

- alert: SandboxExecFailRateHigh
  expr: |
    sum by (tier) (rate(kycai_sandbox_exec_duration_ms_count{outcome="fail"}[10m]))
      /
    sum by (tier) (rate(kycai_sandbox_exec_duration_ms_count[10m]))
    > 0.5
  for: 15m
  labels: {severity: warning}
```

## 4. Cache management

Weekly GC via cron (add on Alex1):

```
0 5 * * 0 root /opt/kyc/scripts/sandbox_cache_gc.sh >>/var/log/kyc-sandbox-gc.log 2>&1
```

Soft caps: pip=10 GB, apt=4 GB, npm=6 GB. Script prunes only when over cap.

## 5. Reaper

Idle sandbox containers are killed after 15 min of inactivity by the
APScheduler job `sandbox_reaper` (30-second interval). Wiring is in
[`src/kycai/jobs/scheduler.py`](../../src/kycai/jobs/scheduler.py) →
`register_all_jobs`.

Manual reap:

```bash
docker ps --filter label=kyc.role=sandbox -q | xargs -r docker rm -f
docker exec kyc-redis-1 redis-cli --scan --pattern 'sandbox:session:*' | \
    xargs -r docker exec -i kyc-redis-1 redis-cli DEL
```

## 6. Known limits

- No persistence between user sessions beyond 15 min idle. Intentional.
- First `apt install` on a given package takes ~3-5 s via squid + apt
  archive download; subsequent sessions hit cache instantly.
- Per-container: 1 CPU core, 1 GB RAM (no swap), 256 PIDs, 512 MB tmpfs
  on `/tmp`. Bigger jobs need a request to raise quotas.
- Only reachable from telegram-bot container → needs the `sandbox-egress`
  docker network to be resolvable (it is; both networks live on Alex1).

## 7. Squid proxy

Runs on `45.12.255.56` (public) / `10.42.53.184` (ZeroTier). Config:

- `/etc/squid/squid.conf` — source-IP + dst-domain ACL
- `/etc/squid/sandbox-allowlist.txt` — one domain per line (`.pypi.org`
  etc.; wildcard form covers apex)

Maintenance:

```bash
ssh root@45.12.255.56
tail -f /var/log/squid/access.log     # live traffic
vi /etc/squid/sandbox-allowlist.txt   # add/remove domain
systemctl reload squid                # no downtime
```

## 8. Emergency disable

Set `SANDBOX_ENABLED=false` in `.env` and recreate the telegram-bot. The
`/code` handler will fall back to the legacy single-shot coder stream
for everyone, regardless of tier.
