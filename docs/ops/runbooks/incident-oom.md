# Incident: GPU OOM on Alex1

## Symptom

- `kyc-vllm-reasoning` or `kyc-vllm-coder` in restart loop.
- `docker logs` shows `torch.cuda.OutOfMemoryError` or
  `RuntimeError: CUDA out of memory`.
- Grafana **vLLM** → "GPU cache usage %" at 100% sustained.
- `/ask` returns `⚠️ Ошибка LLM. Попробуйте позже.`
- `nvidia-smi` shows one process holding near-all of the 96 GB.

## Diagnosis

```bash
# 1. Confirm OOM
docker logs --tail 200 kyc-vllm-reasoning 2>&1 | grep -iE 'oom|out of memory|cuda error'
docker logs --tail 200 kyc-vllm-coder     2>&1 | grep -iE 'oom|out of memory|cuda error'

# 2. Current GPU allocation split
nvidia-smi --query-compute-apps=pid,process_name,used_memory --format=csv

# 3. Per-service allocations from Prometheus
curl -sG 'http://localhost:9090/api/v1/query' --data-urlencode \
  'query=vllm:gpu_cache_usage_perc'

# 4. Check if legacy services were accidentally started (foot-gun)
docker ps --filter name=vllm-8b --filter name=vllm-24b
# Must be empty — those were removed in CN-1.3
```

Baseline (3 live models):
- `vllm-reasoning` — 29 GB VRAM (30 % of 96 GB)
- `vllm-coder` — 32 GB VRAM (40 % of 96 GB as configured)
- Overhead + CUDA graphs — ~10 GB
- Total ~71 GB of 96 GB; 25 GB headroom.

## Recovery

| Cause | Action |
|---|---|
| **Memory leak** (gradual creep after days uptime) | `docker compose up -d --force-recreate vllm-reasoning vllm-coder` — clean slate |
| **Legacy vllm-8b/24b accidentally started** | `docker compose stop vllm-8b vllm-24b && docker compose rm -f vllm-8b vllm-24b`. Those services were removed in CN-1.3; if they exist, compose definitions were rolled back — check git log |
| **Config change pushed gpu_mem_util too high** | Edit `docker-compose.models.v2.yml`: reasoning `0.30` + coder `0.40` must sum ≤ 0.85 (leave 15 % for CUDA graphs + OS). Recreate both services |
| **Runaway request with huge context** | `--max-model-len` on coder was 131072 after CN; if bumped higher, revert. Check for abnormally long prompt in `docker logs kyc-litellm-proxy-1` |
| **Model not in cache → tried to download on-GPU** | HF cache volume full or empty. `docker volume inspect kyc_hf_cache` — if empty, re-run `deployment/scripts/prefetch_models.py` |

## Emergency single-model fallback

If one service OOMs and can't recover, stop it; routing falls back per
`litellm-config.yaml` rules:

```bash
docker compose stop vllm-coder          # coder down -> coder routes to reasoning
docker compose stop vllm-reasoning      # reasoning down -> falls back to chat (Alex2)
```

Bot remains functional in degraded mode — users get slower answers, not errors.

## Post-mortem template

```markdown
# PM: GPU OOM YYYY-MM-DD

Duration: HH:MM-HH:MM
VRAM at peak: NN GB / 96 GB
User impact: {full outage|degraded|none}
Trigger: {config change|leak|legacy service|runaway request}
Root cause: {1-line}
Action items:
  [ ] add Prometheus alert at vllm:gpu_cache_usage_perc > 0.92 for 5 min
  [ ] VRAM budget doc update
```
