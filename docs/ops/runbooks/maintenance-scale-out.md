# Maintenance: Scale out — add a second GPU or a third host

Use this when platform load grows past what a single Blackwell + single 7900 XTX
can handle — p95 TTFT > 10s sustained, or `num_requests_waiting > 4` routine.

## Current capacity baseline

- Alex1 (Blackwell 96 GB): **~16 concurrent requests** tested OK at steady
  state; ~100 tok/s per sequence on reasoning, ~95 tok/s on coder.
- Alex2 (7900 XTX 24 GB): **~4 concurrent requests** with `--parallel 2`
  and 16K context/slot; ~44 tok/s.
- Total throughput ceiling ≈ 20 concurrent users before latency SLO
  degrades (p95 < 30 s e2e).

## Scale-out options (roughly easiest → hardest)

### Option A — add a second Blackwell (or equivalent) to Alex1

**When**: reasoning or coder saturated, room in Alex1 chassis.

**Steps**:

1. Physical install; `nvidia-smi` should show 2 GPUs.
2. Change reservation in `docker-compose.models.v2.yml`:
   - `vllm-reasoning.deploy.resources.reservations.devices.device_ids: ['0']` (keep)
   - `vllm-coder.deploy.resources.reservations.devices.device_ids: ['1']` (new)
3. Bump `gpu_memory_utilization`:
   - reasoning 0.30 → 0.85 (now owns GPU 0 alone)
   - coder     0.40 → 0.85 (now owns GPU 1 alone)
4. Bump `--max-num-seqs` per service from 64 → 128.
5. `docker compose up -d --force-recreate vllm-reasoning vllm-coder`.
6. Re-warmup: `python3 deployment/scripts/warm_up_models.py`.
7. Load-test with
   `uvx --from vllm vllm bench serve --base-url http://localhost:4000 --model kycai` 
   (see `vllm-skills:vllm-bench-serve` skill).

Doubles per-service throughput without touching routing logic.

### Option B — add a third GPU host ("Alex3") behind LiteLLM

**When**: Chat tier on Alex2 is the bottleneck, or you want to geo-distribute.

**Steps**:

1. Provision Alex3 with another GPU. Private-link extension: allocate
   `10.200.0.3/30` (need to change netmask to `/29`) or split into `/30` per pair.
2. Bring up a vLLM or llama.cpp there serving whichever model is hottest.
   Re-use `deployment/alex2/Dockerfile.llamacpp` as template for ROCm, or
   `docker-compose.models.v2.yml` vllm-* block for CUDA.
3. In `litellm-config.yaml`, add a **second entry with the same `model_name`**
   pointing at the new host. LiteLLM's router will load-balance:
   ```yaml
   - model_name: kus-chat
     litellm_params:
       model: openai/kus-chat
       api_base: http://10.200.0.2:8003/v1
       # ... existing config ...
   - model_name: kus-chat                 # second instance — LB-ed
     litellm_params:
       model: openai/kus-chat
       api_base: http://10.200.0.3:8003/v1
       # ... matching sampling ...
   ```
4. Recreate litellm-proxy. Verify in logs that both hosts receive traffic.

LiteLLM's default `routing_strategy: simple-shuffle` spreads load round-robin.

### Option C — split the reasoning and coder into separate projects (true multi-host)

Heaviest change. Only do if Options A+B are exhausted.

1. Move `vllm-coder` to its own docker compose stack on another host; point
   `litellm-config.yaml kus-coder` at the remote host instead of
   `http://vllm-coder:8000/v1`.
2. Alex1's Blackwell fully dedicated to reasoning — bump to single-model
   98 % utilization and 256K context.
3. Prometheus: add the remote target to `prometheus/prometheus.yml` scrape
   configs (like `llamacpp-alex2` job).

## Pre-scale checks

```bash
# Is existing capacity actually saturated? Don't scale prematurely.
curl -sG 'http://localhost:9090/api/v1/query' --data-urlencode \
  'query=max_over_time(vllm:num_requests_running[1h])'        # peak of last hour
curl -sG 'http://localhost:9090/api/v1/query' --data-urlencode \
  'query=max_over_time(vllm:num_requests_waiting[1h])'        # if > 4 sustained: yes

# TTFT p95 at peak
curl -sG 'http://localhost:9090/api/v1/query' --data-urlencode \
  'query=histogram_quantile(0.95, rate(vllm:time_to_first_token_seconds_bucket[1h]))'

# GPU headroom (if > 10 GB free, no scale-out needed yet)
nvidia-smi --query-gpu=memory.free --format=csv,noheader
```

## Rollback / scale-down

All options are reversible by reverting the `docker-compose.models.v2.yml`
and `litellm-config.yaml` edits and recreating the affected services.

## Capacity reference (post-scale-out expectations)

| Config | Max concurrent users (p95 e2e < 30s) | Throughput (tok/s total) |
|---|---|---|
| Current (1 Blackwell + 1 RDNA3) | ~20 | ~400 |
| Option A (2 Blackwells + 1 RDNA3) | ~40 | ~800 |
| Option B (1+1+1, 3 hosts) | ~30 | ~550 |
| Option A + B | ~60 | ~1100 |

Numbers are estimates; re-measure with `vllm bench serve` after the change.
