# Runbook: Full Alex1 Loss

Alex1 (primary host — 32 c EPYC, 96 GB Blackwell, 11 TB data disk) is
unavailable. Hardware failure, datacenter outage, theft, or
compromised beyond recovery. Bot, Postgres, LiteLLM, reasoning and
coder models, Prometheus, Grafana — all offline until Alex1 is restored
or replaced.

Alex2 (RX 7900 XTX, 20 GB usable) is reachable via Tailscale and holds
the offsite rsync mirror of Phase 9B backups.

---

## 1. Trigger

- Alert: `Alex1Unreachable` (blackbox-exporter can't hit the host).
- Tailscale admin panel shows Alex1 offline.
- Cannot SSH to Alex1 either via WAN or private link `10.200.0.1`.

## 2. Detection signals

```bash
# From Alex2 or a laptop
ping -c 3 alex1  # or the public IP
ssh -o ConnectTimeout=5 alex1 uptime
tailscale status | grep -i alex1

# Is it a network issue or full host loss? Try the datacenter console
# (Hetzner Robot, or equivalent).
```

Decide: partial (network only) vs. full (host is dead).

## 3. Immediate containment

If partial (connectivity only):

```bash
# Users will get "service unavailable" from the bot — announce in-channel
# (the Telegram bot IS on Alex1, so announcement has to come via direct
# message or the status page).
# Wait for connectivity. Do NOT fail-over yet.
```

If full (host is gone):

```bash
# Confirm with the hosting provider that the host is not coming back
# within the RTO window (1–4 h).
# If yes, announce "extended outage, restoring service on new host"
# and proceed to Recovery.
```

## 4. Recovery procedure — rebuild on new host

### Step 1 — provision the new host

Target: any NVIDIA Blackwell-class machine; minimum 32 GB VRAM to host
the reasoning model (29 GB). If only Alex2 is available, degraded
service is acceptable (see "Alex2-only degraded mode" below).

- Ubuntu / Debian LTS.
- Docker + NVIDIA Container Toolkit (see `deployment/docs/DEPLOY_GUIDE.md`
  Phase 0).
- Tailscale installed and authenticated.
- `/data` mount on a dedicated disk (11 TB recommended; minimum 200 GB
  for Docker + backups + scratch).

### Step 2 — clone the repo and restore secrets

```bash
# On the new host
sudo mkdir -p /data/projects && cd /data/projects
git clone https://<repo-url>/kyc.git
cd kyc
git checkout master

# Recover .env from a secure store. This is NOT in the git repo.
# Options (in order of preference):
#   1. 1Password / vault: pull secrets
#   2. A pre-seeded copy on Alex2: ssh alex2 'cat /root/kyc-env-backup/.env'
#   3. Reconstruct from .env.example + known secrets
cp /path/to/restored/.env .env
chmod 600 .env
```

### Step 3 — pull Docker images

```bash
docker compose pull
# Model images need HF cache → re-download (≈ 194 GB of model files)
# or rsync from Alex2 if we keep a mirror there (not currently standard).
```

### Step 4 — restore Postgres from Alex2 offsite

```bash
# Pull latest hourly backup from Alex2
mkdir -p /opt/kyc/logs/backups/postgres/hourly
rsync -avP alex2:/data/kyc/backups/kycai/postgres/ \
    /opt/kyc/logs/backups/postgres/

# Start Postgres only
docker compose up -d postgres
docker exec kyc-postgres-1 pg_isready -U kycai -d kycai

# Full DB restore (Mode B from db-restore.md)
LATEST=$(ls -t /opt/kyc/logs/backups/postgres/hourly/*.dump | head -1)
docker cp "$LATEST" kyc-postgres-1:/tmp/restore.dump
docker exec kyc-postgres-1 psql -U kycai -d postgres \
    -c "CREATE DATABASE kycai OWNER kycai;" || true
docker exec kyc-postgres-1 pg_restore \
    --no-owner --no-privileges \
    -U kycai -d kycai /tmp/restore.dump

docker exec kyc-postgres-1 psql -U kycai -d kycai -c \
    "SELECT count(*) FROM users;"
```

### Step 5 — restore vault files

```bash
# Latest daily tarball
rsync -avP alex2:/data/kyc/backups/kycai/vault/ \
    /opt/kyc/logs/backups/vault/
LATEST_VAULT=$(ls -t /opt/kyc/logs/backups/vault/vault-*.tar.gz | head -1)
mkdir -p /opt/kyc/data
tar xzf "$LATEST_VAULT" -C /opt/kyc/data
ls /opt/kyc/data/workspaces | wc -l
```

### Step 6 — bring services up in order

```bash
docker compose up -d postgres redis kafka vault
docker compose up -d prometheus grafana alertmanager
docker compose up -d vllm-reasoning vllm-coder litellm-proxy
docker compose up -d metrics-exporter
docker compose up -d telegram-bot

# Health check each tier
bash scripts/healthcheck.sh  # or /healthcheck slash command
```

### Step 7 — point Telegram at the new host

- Telegram uses long-poll in the current deployment, so no DNS change
  is required; the bot will start polling as soon as it comes up.
- If a webhook deployment is active instead, update the BotFather
  webhook URL to the new Tailscale / public hostname.

### Alex2-only degraded mode

If no Blackwell host is available, degrade:

- Disable `vllm-reasoning` and `vllm-coder` in the compose overlay —
  route all traffic to `kus-chat` on Alex2 (llama.cpp ROCm).
- Post an announcement in the Telegram channel that /think and /code
  are temporarily degraded to the chat tier.
- Track recovery to full capacity separately.

## 5. Verification

```bash
# All 19+ containers up
docker compose ps --format '{{.Service}}\t{{.Status}}' | grep -v Up  # expect empty

# Metrics scrape
curl -sf http://localhost:9201/metrics | head -3
curl -sf http://localhost:9090/api/v1/targets | jq '.data.activeTargets | length'

# User-facing smoke
# Telegram: /start, /ask hi, /note list
```

## 6. Post-incident action items

- [ ] File incident under `docs/dr/incidents/YYYY-MM-DD-full-alex1-loss.md`.
- [ ] Root cause with hosting provider (hardware failure report,
      datacenter event report, etc.).
- [ ] If recovery exceeded RTO, review each step and identify time
      sinks — image pulls and model downloads are typical culprits.
- [ ] Consider pre-seeding HF model cache on Alex2 or on S3 so step 3
      is faster next time.
- [ ] Reconfirm offsite backup cadence was respected throughout the
      outage.

## 7. RTO / RPO achieved

| Date | Scenario | RPO | RTO | Notes |
|---|---|---|---|---|
| — | — | — | — | Not yet exercised in production — next drill 2026-Q4 |
