# Incident: Alex2 offline / unreachable

## Symptom

- `kus-chat` requests timing out or returning 502.
- Prometheus target `llamacpp-alex2` shows `up=0` for > 1 min.
- Grafana **LiteLLM Proxy — KyC** → routing to `kus-chat` fails; fallback
  to `kus-reasoning` engaging (visible in litellm-proxy logs as `fallback`).
- `ssh alex2 hostname` fails or hangs.

## Diagnosis

```bash
# 1. Network layer — private link up?
ping -c 5 -W 2 10.200.0.2                   # RTT < 1 ms expected
ip -br link show eno1                        # should be UP

# 2. SSH layer
ssh -o ConnectTimeout=5 -o BatchMode=yes alex2 hostname
# If this fails: host is down, key broken, or firewall blocking

# 3. Container layer (only works if SSH is OK)
ssh alex2 'docker ps --filter name=llamacpp'
ssh alex2 'docker inspect -f "{{.State.Health.Status}}" kyc-llamacpp-chat'

# 4. HTTP layer
curl -sfm 5 http://10.200.0.2:8003/health
```

## Fallback behaviour (automatic)

LiteLLM's router already has fallbacks configured (`litellm-config.yaml`):

```yaml
fallbacks:
  - kus-chat: ["kus-reasoning"]        # chat down -> reasoning picks up
  - kus-reasoning: ["kus-chat"]        # reasoning down -> chat picks up
  - kus-coder: ["kus-reasoning"]       # coder down -> reasoning picks up

context_window_fallbacks:
  - kus-chat: ["kus-reasoning"]        # >131K context escalates to reasoning (262K)
```

So users keep getting answers — slower + different style but no errors.
Verify fallback is firing:

```bash
docker logs kyc-litellm-proxy-1 --tail 100 | grep -iE 'fallback|unavailable'
```

## Recovery

| Failure | Action |
|---|---|
| **Private link down** | Check physical cable, `ip link set eno1 up` on Alex1, `ip link set enp7s0 up` on Alex2. If Alex2 has no out-of-band access — need physical console. |
| **Alex2 host down** | Wake-on-LAN if configured, else physical. On boot Alex2 auto-starts the container via `restart: unless-stopped`. |
| **SSH auth broken** | Verify `~/.ssh/id_ed25519` on Alex1 matches `~/.ssh/authorized_keys` on Alex2. Last resort: physical console + re-add pubkey. |
| **llamacpp-chat crash** | `ssh alex2 'cd /data/kyc/deployment/alex2 && docker compose -f docker-compose.alex2.yml restart'` — takes 2-5 min to reload GGUF. |
| **ROCm driver issue** | `ssh alex2 'dmesg | tail -50'` — look for `amdgpu` errors. Reboot Alex2 if kernel-level. |
| **Model file gone / corrupted** | Re-rsync: on Alex1 `rsync -avP /data/projects/kyc/kyc_hf_cache/hub/models--Youssofal--*/snapshots/*/Qwen3.6-35B-A3B-Abliterated-Heretic-Q4_K_M.gguf alex2:/data/kyc/models/gguf/` |

## Verifying recovery

```bash
# Alex2 stack back up
ssh alex2 'docker inspect -f "{{.State.Health.Status}}" kyc-llamacpp-chat'   # -> healthy

# Prometheus picks it back up within 15s scrape interval
curl -sG 'http://localhost:9090/api/v1/query' --data-urlencode \
  'query=up{job="llamacpp-alex2"}'

# End-to-end kus-chat works
MASTER_KEY=$(grep ^LITELLM_MASTER_KEY /data/projects/kyc/.env | cut -d= -f2)
curl -sS -X POST http://localhost:4000/v1/chat/completions \
  -H "Authorization: Bearer $MASTER_KEY" -H 'Content-Type: application/json' \
  -d '{"model":"kus-chat","messages":[{"role":"user","content":"hi"}],"max_tokens":8}'
```

## Post-mortem template

```markdown
# PM: Alex2 offline YYYY-MM-DD

Duration: HH:MM-HH:MM (detected HH:MM, resolved HH:MM)
Detection source: {Prometheus alert|user report|manual check}
Fallback fired: {yes, routes X succeeded via kus-reasoning | no, why}
User impact: {degraded: N% slower|no impact|full: N users got 500}
Root cause: {layer: network|host|container|model|driver; details}
Action items:
  [ ] add Prometheus alert `up{job="llamacpp-alex2"}==0 for 2m` if not present
  [ ] OOB console for Alex2
  [ ] automate GGUF mtime check -> alert
```
