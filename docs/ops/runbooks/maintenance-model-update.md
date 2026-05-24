# Maintenance: Update a model

Use this when swapping the underlying weights for `kus-reasoning`, `kus-coder`,
or `kus-chat` — e.g. new huihui/sakamakismile release, switching between NVFP4
and FP8, or moving to a different tokenizer.

## Pre-checks

1. **Storage** — new model fits. Rule of thumb: current cache + new model size
   × 1.2 must fit in `/data`:
   ```bash
   df -h /data
   docker volume inspect kyc_hf_cache --format '{{.Mountpoint}}' \
     | xargs du -sh
   ```

2. **VRAM budget** — new size must fit within available after the other 2 models
   are loaded. The split today is:
   - reasoning 30 % (29 GB) + coder 40 % (32 GB) + overhead ~ 71 GB / 96 GB
   - If new model is larger, adjust `--gpu-memory-utilization` in
     `docker-compose.models.v2.yml` to keep sum ≤ 0.85.

3. **Rollback anchor** — tag current state:
   ```bash
   cd /data/projects/kyc
   git tag -a pre-model-swap-$(date +%Y%m%d) -m "before model swap"
   ```

## Procedure

### Step 1 — download new model to `kyc_hf_cache`

Use the existing prefetch script (resumable, hf_transfer-accelerated):

```bash
cd /data/projects/kyc
export HF_TOKEN=$(grep ^HF_TOKEN .env | cut -d= -f2)
export HF_HUB_ENABLE_HF_TRANSFER=1

# Edit deployment/scripts/prefetch_models.py if the HF ID / filters differ,
# OR for a one-off:
docker run -d --name kyc-prefetch-newmodel \
  -v kyc_hf_cache:/hf-cache \
  -e HF_HOME=/hf-cache \
  -e HF_TOKEN=$HF_TOKEN \
  -e HF_HUB_ENABLE_HF_TRANSFER=1 \
  python:3.14-slim \
  bash -c "pip install -q huggingface_hub hf_transfer && \
    python -c \"from huggingface_hub import snapshot_download; \
    snapshot_download('<HF_REPO_ID>', allow_patterns=['*.safetensors','*.json','tokenizer*'])\""

# Monitor
docker logs -f kyc-prefetch-newmodel
docker rm -f kyc-prefetch-newmodel
```

### Step 2 — update compose command

Edit `docker-compose.models.v2.yml`, the relevant service (`vllm-reasoning`
or `vllm-coder`) `command:` block:
- change `<HF_REPO_ID>` on the `serve` line
- update `--max-model-len`, `--gpu-memory-utilization` if model size differs
- update `--kv-cache-dtype` if going between NVFP4 and FP8
- update `--reasoning-parser` / `--tool-call-parser` if tokenizer differs

Then update `litellm-config.yaml` to reflect the new `base_model` in the
`model_info` block for the same `model_name`.

### Step 3 — recreate service

```bash
cd /data/projects/kyc
docker compose up -d --force-recreate --no-deps <service-name>
docker compose logs -f <service-name>     # watch for "Application startup complete"
```

Typical first-load time: 3-5 min (JIT kernel compile + model mmap).

### Step 4 — verify

```bash
# Basic health
docker compose ps | grep <service-name>   # -> Up (healthy)

# Served model id matches expectation
docker exec kyc-litellm-proxy-1 python3 -c \
  "import urllib.request,json; print(json.load(urllib.request.urlopen('http://<service>:8000/v1/models'))['data'][0]['id'])"

# Smoke test via kycai alias
MASTER_KEY=$(grep ^LITELLM_MASTER_KEY .env | cut -d= -f2)
curl -sS -X POST http://localhost:4000/v1/chat/completions \
  -H "Authorization: Bearer $MASTER_KEY" -H 'Content-Type: application/json' \
  -d '{"model":"kycai","messages":[{"role":"user","content":"Reference prompt for new model"}],"max_tokens":50}'

# Full test suite (sampling assertions, routing assertions)
source /tmp/kyc-test-venv/bin/activate
pytest tests/unit/ -q
RUN_INTEGRATION=1 pytest tests/integration/ -q
```

### Step 5 — warmup

```bash
python3 deployment/scripts/warm_up_models.py
```

### Step 6 — delete old model weights (only after verification)

Free disk space after 24-48 h of stable running:

```bash
docker run --rm -v kyc_hf_cache:/hf-cache alpine \
  sh -c "rm -rf /hf-cache/hub/models--<OLD_REPO_ID_WITH_--_SEPARATORS>"
```

## Rollback (if new model misbehaves)

```bash
cd /data/projects/kyc
git checkout pre-model-swap-$(date +%Y%m%d) -- docker-compose.models.v2.yml litellm-config.yaml
docker compose up -d --force-recreate --no-deps <service-name>
```

Old weights are still in `kyc_hf_cache` if Step 6 not done yet.

## Post-maintenance note

Update `CLAUDE.md` models table and `README.md` architecture diagram if the
new model changes the user-facing story (new abliteration method, different
context length, different tokenizer).
