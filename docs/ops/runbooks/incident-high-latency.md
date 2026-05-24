# Incident: High LLM latency (TTFT > 10s or end-to-end p95 > 30s)

## Symptom

- Users report `/ask` feels slow; Telegram typing indicator persists 10+ seconds
  before any tokens arrive.
- Grafana dashboard **LiteLLM Proxy — KyC** → "Time-to-first-token p95 by model"
  shows any model > 10 s sustained.
- Grafana dashboard **vLLM** → "E2E request latency" p95 > 30 s.
- Prometheus alert `litellm_request_total_latency_metric` p95 breaches its SLO.

## Diagnosis

```bash
# 1. Which tier is slow?
curl -sG 'http://localhost:9090/api/v1/query' --data-urlencode \
  'query=histogram_quantile(0.95, sum by (le,model) (rate(litellm_llm_api_time_to_first_token_metric_bucket[5m])))'

# 2. Is it a specific backend?
docker compose logs --tail 100 vllm-reasoning | grep -iE 'warmup|loading|error|oom'
docker compose logs --tail 100 vllm-coder     | grep -iE 'warmup|loading|error|oom'
ssh alex2 'docker logs --tail 100 kyc-llamacpp-chat'

# 3. GPU saturation?
nvidia-smi --query-gpu=utilization.gpu,memory.used,temperature.gpu --format=csv,noheader
ssh alex2 'rocm-smi --showuse'

# 4. Concurrent requests in flight?
curl -sG 'http://localhost:9090/api/v1/query' --data-urlencode \
  'query=vllm:num_requests_running'
```

Expected baseline (healthy stack, idle): TTFT < 2 s, e2e p95 < 8 s.

## Recovery

| Root cause | Action |
|---|---|
| Cold model (post-restart) | Run `python3 deployment/scripts/warm_up_models.py` — JIT kernel compile is ≈ 3-5 min on first request |
| GPU thermal throttle (Alex1 temp > 85 °C) | Check fan + cooling; set `nvidia-smi -pl 350` (W cap) if recurring |
| Concurrent request pile-up | Check `vllm:num_requests_waiting` in Grafana — if > 4 for > 2 min, bump `--max-num-seqs` from 64 to 96 in `docker-compose.models.v2.yml` then `docker compose up -d --force-recreate vllm-reasoning` |
| Alex2 private-link slow | `ping -c 5 10.200.0.2` from Alex1 — RTT should be < 1 ms. If > 5 ms, check eno1/enp7s0 link status |
| KV cache full | Reduce `--max-model-len` to 131072 on vllm-reasoning (from 262144) |

## Post-mortem template

```markdown
# PM: High LLM latency YYYY-MM-DD

Duration: HH:MM-HH:MM (T minutes)
User impact: N Telegram users affected, M requests > 30s e2e
Trigger: {thermal|cold start|concurrent pile-up|network|other}
Root cause: {1-line}
Timeline:
  HH:MM — first alert
  HH:MM — diagnosed cause
  HH:MM — mitigation applied
  HH:MM — baseline restored
Action items:
  [ ] tracking / prevention
  [ ] doc / runbook update
```
