# Phase 7B Revised Brief v2 — Model Migration with KV Swap Offload

**Версия:** v2 (supersedes HANDOFF errors)  
**Created:** 2026-04-21  
**Status:** Ready for Claude Code autonomous execution
**Option A patch:** 2026-04-21 — see "Option A finalized" block below

---

## 🚨 CRITICAL — READ FIRST

This brief **supersedes** any conflicting information in:
- `logs/phase-7-HANDOFF.md` (contained model ID errors: "67B" should be "35B-A3B", "7B" should be "30B-A3B")
- `docs/ops/phase-7-autonomous-brief.md` Phase 7B section (outdated, pre-KV-offload strategy)

**Authoritative source is THIS file only.**

---

## ✅ Option A finalized — 2026-04-21 (overrides original sections below)

After Commit 3, HuggingFace pre-flight (see
`logs/PAUSE-PHASE-7B-COMMIT-4-MODEL-AVAILABILITY.md`) revealed that the
original brief's heavy and coder repos do not ship vLLM-loadable FP8
quants. User selected **Option A — Minimal Change + Full Uncensored**:

| Slot | Decision | Repo / source | Backend / port |
|---|---|---|---|
| HEAVY | **NOT migrated.** Keep current production. | `sakamakismile/Huihui-Qwen3.6-35B-A3B-abliterated-NVFP4` (already running) | vLLM, current port (no change) |
| CODER | **Migrate to abliterated.** Download BF16, on-the-fly FP8 quant by vLLM. | `huihui-ai/Huihui-Qwen3-Coder-30B-A3B-Instruct-abliterated` (~60 GB BF16) | vLLM, **Alex1:8005**, `--quantization fp8 --dtype bfloat16` |
| LIGHT | **Migrate to abliterated.** | `mradermacher/Huihui-Qwen3.5-9B-abliterated-GGUF` `Huihui-Qwen3.5-9B-abliterated.Q5_K_M.gguf` | llama.cpp, Alex2:8080 (new container `kyc-llamacpp-light`) |
| EMBEDDING | **New deployment.** | `Qwen/Qwen3-Embedding-0.6B-GGUF` `Qwen3-Embedding-0.6B-Q8_0.gguf` | llama.cpp, Alex2:8084 (new container `kyc-llamacpp-embedding`) |

**Net commit changes (12 commits total instead of 14):**
- ✅ Commits 1–3: prep done (already on phase-7-work HEAD)
- 🔧 **Commit 4 (modified)**: download CODER BF16 only (~60 GB to `/data/models/coder/` on Alex1). Heavy download removed.
- 🔧 **Commit 5 (modified)**: light repo switched from non-existent bartowski to mradermacher fallback (brief already pre-blesses this).
- ❌ **Commit 6 SKIPPED** — heavy stays running.
- ✅ Commit 7 unchanged — decom old kus-coder (censored Qwen FP8).
- ✅ Commit 8 unchanged — decom old kyc-llamacpp-chat.
- ❌ **Commit 9 SKIPPED** — heavy stays running.
- 🔧 **Commit 10 (modified)**: container renamed to **`kyc-vllm-coder-new`** (avoids
  collision with the decom'd-but-not-yet-pruned `kyc-vllm-coder`); vLLM command
  adds `--dtype bfloat16` for on-the-fly FP8 quantization from BF16; healthcheck
  `start_period: 300s` (5 min grace — quantization + warmup happens at load).
  Expected runtime VRAM ~30 GB.
- ✅ Commit 11 unchanged — deploy light + embedding on Alex2.
- 🔧 **Commit 12 (modified)**: LiteLLM aliases switch only for `coder`, `light`,
  `embedding`. `heavy` alias stays untouched (still points at current production
  reasoning endpoint).
- ✅ Commits 13, 14 unchanged.

**Future upgrades** (tracked in `logs/phase-7B-future-upgrades.md`): when
pre-quantized FP8 abliterated heavy or coder versions land on HF (Li101 /
nDimensional / native huihui FP8), swap is a 1–2-commit follow-up session.

**Revised VRAM math (Option A):**

```
Alex1 (96 GB VRAM):
  sakamakismile heavy NVFP4 (untouched): ~29 GB
  new-coder Qwen3-Coder-30B FP8 (on-the-fly from BF16): ~30 GB weights
    + KV "hot": ~6 GB VRAM, --swap-space 15 → CPU RAM
  kyc-readerlm: ~4 GB
  ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
  TOTAL: ~69 GB / 96 GB. ~27 GB headroom. Safe.

Alex2 (~21.5 GB usable VRAM):
  new-light huihui 9B Q5_K_M: ~7 GB weights + ~8 GB KV (32K, parallel=8) = ~15 GB
  embedding Qwen3-Embedding-0.6B Q8_0: ~1 GB
  ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
  TOTAL: ~16 GB / 21.5 GB. ~5 GB headroom. Safe.
```

**Downtime windows reduced to 1** (only between Commit 7 and Commit 10);
chat tier (Alex2) is also briefly down between Commit 8 and Commit 11.

The original sections below remain for reference; the Option A overrides above
take precedence anywhere they conflict.

---

## 📋 User's finalized decisions (all confirmed)

| Decision | Value | Rationale |
|---|---|---|
| Embedding model | `Qwen/Qwen3-Embedding-0.6B` | Consistent Qwen3 family, Matryoshka support |
| VRAM strategy | Big Bang + KV offload to CPU RAM | Max context, simplest architecture |
| Housekeeping | BEFORE Phase 7B main work (3 prep commits) | Clean slate, easier debugging |
| Max context | Native maximums (65K heavy, 131K coder) | No compromises, KV offload handles pressure |
| kyc-api-blue/green | **DO NOT TOUCH — user's personal auto-update system** | User runs Watchtower-like container for Ubuntu dep updates, unrelated to KycAI |
| ReaderLM location | Keep on Alex1:8083 | No migration needed |

---

## 🧮 VRAM math with KV offload (verified with real model sizes)

### Alex1 (96 GB VRAM, 436 GB CPU RAM)

```
TARGET STATE:
  new-heavy    HauhauCS Qwen3.6-35B-A3B FP8:
    weights (VRAM):                  ~35 GB
    KV "hot" (active batches):        ~8 GB VRAM  
    KV "cold" (--swap-space 20):      ~7 GB → CPU RAM (of 20 allocated)
    Effective VRAM footprint:        ~43 GB
    Max context:                     65536 tokens (native)

  new-coder    huihui Qwen3-Coder-30B-A3B FP8:
    weights (VRAM):                  ~30 GB
    KV "hot":                         ~6 GB VRAM
    KV "cold" (--swap-space 15):      ~6 GB → CPU RAM (of 15 allocated)
    Effective VRAM footprint:        ~36 GB
    Max context:                    131072 tokens (native)

  kyc-readerlm (keep from Phase 7A): ~4 GB VRAM

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
TOTAL VRAM USAGE:                     83 GB / 96 GB
VRAM HEADROOM:                        13 GB ✅ SAFE
CPU RAM for KV swap:                  13 GB / 436 GB ✅ PLENTY
```

### Alex2 (24 GB VRAM, 914 GB disk after LVM extend)

```
TARGET STATE:
  new-light    huihui Qwen3.5-9B Q5_K_M GGUF:
    weights (VRAM):                  ~7 GB
    KV cache @ 32K ctx, parallel=8:   ~8 GB
    Effective VRAM:                  ~15 GB

  embedding    Qwen3-Embedding-0.6B Q8_0 GGUF:
    weights + runtime:                ~1-2 GB VRAM

  kyc-crawl4ai (keep from Phase 7A): ~0 GB VRAM (CPU only, Playwright)

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
TOTAL VRAM USAGE:                     17 GB / 24 GB
VRAM HEADROOM:                        7 GB ✅ COMFORTABLE
Disk usage (/):                       ~80 GB / 914 GB ✅ PLENTY
```

---

## 🎯 Exact model IDs (copy-paste from HuggingFace, NO errors)

```
HEAVY (reasoning):
  huggingface-cli download HauhauCS/Qwen3.6-35B-A3B-Uncensored-HauhauCS-Aggressive
  Expected size: ~35 GB FP8 (or BF16 if FP8 not available — check HF first)
  Target path: /data/models/heavy/

CODER:
  huggingface-cli download huihui-ai/Huihui-Qwen3-Coder-30B-A3B-Instruct-abliterated
  Expected size: ~30 GB FP8
  Target path: /data/models/coder/

LIGHT (on Alex2):
  huggingface-cli download bartowski/huihui-ai_Huihui-Qwen3.5-9B-abliterated-GGUF \
    --include "huihui-ai_Huihui-Qwen3.5-9B-abliterated-Q5_K_M.gguf"
  Expected size: ~7 GB
  Target path: /data/models/light/

EMBEDDING (on Alex2):
  huggingface-cli download Qwen/Qwen3-Embedding-0.6B-GGUF \
    --include "Qwen3-Embedding-0.6B-Q8_0.gguf"
  Expected size: ~700 MB
  Target path: /data/models/embedding/
```

**Fallback if official GGUF quants not available:** use `mradermacher/*-GGUF` community conversions (user has pre-approved this quantizer in Phase 7A for ReaderLM-v2).

---

## 📊 14 atomic commits (structured for 2-session execution)

### SESSION A (Prep + Download + Deploy) — ~3 hours

**PREP (3 commits) — Housekeeping BEFORE main work:**

**Commit 1: `chore(infra): cleanup Alex1 orphans`**
```bash
# Remove orphan exited container from 5 days ago
docker rm vllm-qwen3-fp8 2>/dev/null

# Remove unused vllm/vllm-openai:latest (orphan was using it)
docker rmi vllm/vllm-openai:latest

# Remove mistakenly pulled llama.cpp image (never used)
docker rmi ghcr.io/ggml-org/llama.cpp:server-cuda13 2>/dev/null

# Dangling cleanup
docker image prune -f

# Verify
df -h /
docker system df
```
**Acceptance:** 
- `docker ps -a | grep vllm-qwen3-fp8` returns empty
- `docker images` no longer shows `vllm/vllm-openai:latest` or `server-cuda13`
- All Phase 7A services still healthy (`kyc-readerlm`, `kyc-telegram-bot-1`, others)
- `make test-all` → 399 passed 3 skipped (unchanged)

**Commit 2: `chore(infra): cleanup Alex2 legacy`**
```bash
ssh alex2

# Build cache from failed vllm-rocm attempts
docker builder prune -af

# Unused ROCm image (tried, abandoned in favor of llamacpp)
docker rmi vllm/vllm-openai-rocm:latest

# Legacy volume pre-llamacpp-refactor
docker volume rm kyc_hf_cache  # Has 0 links, safe to remove

# Dangling cleanup
docker image prune -f
```
**Acceptance:**
- `docker system df` shows reduction of ~79 GB (build cache + image + volume)
- `kyc-llamacpp-chat` + `kyc-crawl4ai` still healthy
- Telegram bot still responds to ping (from Alex1, not directly affected by Alex2 cleanup)

**Commit 3: `docs(infra): post-cleanup state snapshot`**
```bash
# Capture clean state for historical record
docker compose ps > logs/phase-7B-prep-services.txt
ssh alex2 'docker compose -f /data/kyc/deployment/alex2/docker-compose.alex2.yml ps' >> logs/phase-7B-prep-services.txt
nvidia-smi > logs/phase-7B-prep-gpu-alex1.txt
ssh alex2 nvidia-smi > logs/phase-7B-prep-gpu-alex2.txt
df -h > logs/phase-7B-prep-disk-alex1.txt
ssh alex2 df -h > logs/phase-7B-prep-disk-alex2.txt

# Markdown summary
cat > docs/ops/phase-7B-prep-state.md << 'EOF'
# Post-Cleanup State (Phase 7B-Prep complete)

## Alex1
- VRAM: 75 GB used / 96 GB (kus-reasoning 40, kus-coder 31, readerlm 4)
- Disk: freed ~36 GB
- Containers: 23 running (target before Phase 7B-Deploy)

## Alex2
- VRAM: 19 GB used / 21.5 GB (llamacpp-chat 19)
- Disk: 914 GB / with ~800 GB free after cleanup
- Containers: 2 running (llamacpp-chat, crawl4ai)

## Next: Phase 7B-Download
EOF
```
**Acceptance:** State files committed, Phase 7B-Download ready to proceed.

---

**DOWNLOAD (2 commits) — Pull new models:**

**Commit 4: `feat(models): download Alex1 models to /data/models/`**

> ⚠️ **Option A override (2026-04-21)** — see top of brief.
> Heavy download is REMOVED (heavy stays as current sakamakismile NVFP4).
> Only download CODER BF16 (~60 GB) to `/data/models/coder/`.
> Use `hf download` (CLI was renamed; `huggingface-cli` is deprecated).

```bash
# Option A — coder only
mkdir -p /data/models/coder

hf download huihui-ai/Huihui-Qwen3-Coder-30B-A3B-Instruct-abliterated \
  --local-dir /data/models/coder/

du -sh /data/models/coder/   # expect ~58–62 GB BF16
```
**Expected download time:** ~20–40 min (~60 GB on the existing /data link).
**Acceptance (Option A):**
- `du -sh /data/models/coder` shows ~60 GB
- No download errors
- `/data` still has >>50 GB free (Alex1 /data is 11 TB)

**Commit 5: `feat(models): download Alex2 models to /data/models/`**

> ⚠️ **Option A override (2026-04-21)** — bartowski repo does not exist
> on HF. Use the brief's pre-blessed `mradermacher` fallback directly.
> `huggingface-cli` is deprecated; use `hf` on Alex2 too.

```bash
ssh alex2 << 'REMOTE'
set -e
mkdir -p /data/models/light /data/models/embedding

# Light — mradermacher Q5_K_M (Option A confirmed)
hf download mradermacher/Huihui-Qwen3.5-9B-abliterated-GGUF \
  --include "Huihui-Qwen3.5-9B-abliterated.Q5_K_M.gguf" \
  --local-dir /data/models/light/

# Embedding — Qwen official GGUF Q8_0
hf download Qwen/Qwen3-Embedding-0.6B-GGUF \
  --include "Qwen3-Embedding-0.6B-Q8_0.gguf" \
  --local-dir /data/models/embedding/

du -sh /data/models/light/ /data/models/embedding/
REMOTE
```
**Expected download time:** 5-15 min (~8 GB total)
**Acceptance:** Files downloaded, sizes reasonable, Alex2 disk still plenty of free space.

---

**DEPLOY (6 commits) — Decommission old, deploy new:**

**Commit 6: `refactor(models): decommission kus-reasoning old`**

> ❌ **SKIPPED under Option A (2026-04-21)** — heavy stays as the current
> sakamakismile/Huihui-Qwen3.6-35B-A3B-abliterated-NVFP4 deployment.
> Do not stop or remove the vllm-reasoning container in this phase.

(Original spec preserved below for reference.)

```bash
# Verify what's running
docker compose ps vllm-reasoning

# Graceful stop (allow in-flight requests)
docker compose stop -t 60 vllm-reasoning

# Remove container (keep volume for potential rollback within 7 days)
docker compose rm -f vllm-reasoning

# Verify VRAM freed
nvidia-smi
# Expected: ~40 GB freed
```
**🚨 DOWNTIME START:** Reasoning endpoint now returns 503 until Commit 9 completes.
**Acceptance:** `docker ps | grep reasoning` empty, `nvidia-smi` shows ~35 GB free.

**Commit 7: `refactor(models): decommission kus-coder old`**
```bash
docker compose stop -t 60 vllm-coder
docker compose rm -f vllm-coder
nvidia-smi
# Expected: ~75 GB VRAM free on Alex1 now (readerlm still 4 GB)
```
**🚨 DOWNTIME:** Coder endpoint also 503 now.
**Acceptance:** Old containers gone, VRAM free ~75 GB.

**Commit 8: `refactor(models): decommission kyc-llamacpp-chat old`**
```bash
ssh alex2

docker compose -f /data/kyc/deployment/alex2/docker-compose.alex2.yml stop -t 60 llamacpp-chat
docker compose -f /data/kyc/deployment/alex2/docker-compose.alex2.yml rm -f llamacpp-chat
nvidia-smi
# Expected: ~19 GB VRAM freed on Alex2
```
**🚨 FULL LLM DOWNTIME:** All 3 old models now gone. Bot will return "Model unavailable" for any LLM request until deploy commits complete.
**Acceptance:** Alex2 has ~2 GB VRAM used (only crawl4ai is CPU-only, so really 0 GB + overhead).

**Commit 9: `feat(models): deploy new-heavy on Alex1:8004 with KV swap offload`**

> ❌ **SKIPPED under Option A (2026-04-21)** — no new heavy deployment.
> The 96 GB Blackwell continues serving the current sakamakismile NVFP4
> reasoning model on its existing port (no port-8004 service is created).

(Original spec preserved below for reference.)

```yaml
# Add to docker-compose.models.v2.yml (or new file):
services:
  vllm-heavy:
    image: vllm/vllm-openai:cu130-nightly
    container_name: kyc-vllm-heavy
    runtime: nvidia
    environment:
      - CUDA_VISIBLE_DEVICES=0
      - VLLM_USE_MODELSCOPE=false
    volumes:
      - /data/models/heavy:/model:ro
      - /data/kyc/cache/huggingface:/root/.cache/huggingface
    command: >
      --model /model
      --served-model-name heavy
      --port 8004
      --max-model-len 65536
      --gpu-memory-utilization 0.48
      --swap-space 20
      --reasoning-parser qwen3
      --enable-prefix-caching
      --quantization fp8
    ports:
      - "8004:8004"
    networks:
      - kus-internal
    restart: unless-stopped
    healthcheck:
      test: ["CMD", "curl", "-f", "http://localhost:8004/health"]
      interval: 30s
      timeout: 10s
      retries: 5
      start_period: 180s
```

```bash
docker compose -f docker-compose.models.v2.yml up -d vllm-heavy

# Wait for startup (3-5 minutes for model load)
sleep 30
docker logs -f kyc-vllm-heavy 2>&1 | grep -i "application startup complete" &
WAIT_PID=$!
sleep 300  # Max 5 min wait
kill $WAIT_PID 2>/dev/null

# Smoke test
curl http://localhost:8004/health
curl http://localhost:8004/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"heavy","messages":[{"role":"user","content":"привет, как дела"}],"max_tokens":50}'
```
**Acceptance:** 
- Health check returns 200
- Chat completion returns valid response
- `nvidia-smi` shows ~43 GB VRAM used by heavy
- `docker logs kyc-vllm-heavy | grep "KV cache"` shows KV blocks allocated
- No errors in logs

**Commit 10: `feat(models): deploy new-coder on Alex1:8005 with KV swap offload`**

> 🔧 **Modified under Option A (2026-04-21)**:
> - Container renamed to **`kyc-vllm-coder-new`** so it can coexist with the
>   decom'd-but-not-yet-pruned `kyc-vllm-coder` if cleanup races.
> - Added `--dtype bfloat16` so vLLM does on-the-fly FP8 quantization from BF16
>   safetensors (no pre-quantized FP8 of huihui coder is published).
> - `start_period: 300s` (5 min) — load + FP8 quantization + warmup is slower
>   than a pre-quantized model.

```yaml
services:
  vllm-coder:
    image: vllm/vllm-openai:cu130-nightly
    container_name: kyc-vllm-coder-new
    runtime: nvidia
    environment:
      - CUDA_VISIBLE_DEVICES=0
    volumes:
      - /data/models/coder:/model:ro
      - /data/kyc/cache/huggingface:/root/.cache/huggingface
    command: >
      --model /model
      --served-model-name coder
      --port 8005
      --max-model-len 131072
      --gpu-memory-utilization 0.38
      --swap-space 15
      --enable-auto-tool-choice
      --tool-call-parser qwen3_coder
      --enable-prefix-caching
      --quantization fp8
      --dtype bfloat16
    ports:
      - "8005:8005"
    networks:
      - kus-internal
    restart: unless-stopped
    healthcheck:
      test: ["CMD", "curl", "-f", "http://localhost:8005/health"]
      interval: 30s
      timeout: 10s
      retries: 5
      start_period: 300s
```

```bash
docker compose -f docker-compose.models.v2.yml up -d vllm-coder
sleep 300  # longer wait for 131K context init
curl http://localhost:8005/health
curl http://localhost:8005/v1/chat/completions \
  -d '{"model":"coder","messages":[{"role":"user","content":"Write a Python function that sorts a list"}],"max_tokens":100}'
nvidia-smi
```
**Acceptance:**
- Health 200, chat completion works with code output
- `nvidia-smi` shows total ~83 GB VRAM used (heavy 43 + coder 36 + readerlm 4)
- VRAM headroom ~13 GB verified

**Commit 11: `feat(models): deploy new-light + embedding on Alex2`**
```bash
ssh alex2
# Edit /data/kyc/deployment/alex2/docker-compose.alex2.yml
```

```yaml
services:
  llamacpp-light:
    image: kycai/llamacpp-rocm:latest
    container_name: kyc-llamacpp-light
    runtime: amd
    devices:
      - /dev/kfd
      - /dev/dri
    volumes:
      - /data/models/light:/models:ro
    command: >
      --model /models/huihui-ai_Huihui-Qwen3.5-9B-abliterated-Q5_K_M.gguf
      --host 0.0.0.0
      --port 8080
      -c 32768
      -ngl 99
      -fa
      --parallel 8
      --metrics
      --api-key-required
    ports:
      - "8080:8080"
    networks:
      - kus-internal
    restart: unless-stopped
    healthcheck:
      test: ["CMD", "curl", "-f", "http://localhost:8080/health"]
      interval: 30s

  llamacpp-embedding:
    image: kycai/llamacpp-rocm:latest
    container_name: kyc-llamacpp-embedding
    runtime: amd
    devices:
      - /dev/kfd
      - /dev/dri
    volumes:
      - /data/models/embedding:/models:ro
    command: >
      --model /models/Qwen3-Embedding-0.6B-Q8_0.gguf
      --host 0.0.0.0
      --port 8084
      --embedding
      -c 8192
      -ngl 99
      --pooling mean
      --metrics
    ports:
      - "8084:8084"
    networks:
      - kus-internal
    restart: unless-stopped
```

```bash
docker compose -f /data/kyc/deployment/alex2/docker-compose.alex2.yml up -d llamacpp-light llamacpp-embedding
sleep 60

# Smoke test both
curl http://10.200.0.2:8080/health
curl http://10.200.0.2:8080/v1/chat/completions \
  -d '{"model":"light","messages":[{"role":"user","content":"привет"}],"max_tokens":30}'

curl http://10.200.0.2:8084/health
curl http://10.200.0.2:8084/v1/embeddings \
  -d '{"model":"embedding","input":"привет мир"}'
```
**Acceptance:**
- Both services healthy
- Light returns reasonable chat response
- Embedding returns 1024-dim vector
- `nvidia-smi` on Alex2 shows ~17 GB used (7 light + 1 embedding + overhead)

---

### END OF SESSION A — 🚨 WRITE HANDOFF

After Commit 11, write `logs/phase-7B-session-A-complete.md`:

```markdown
# Phase 7B Session A complete

## Commits landed (11)
| # | SHA | Description |
[...]

## Services state
Alex1: kyc-vllm-heavy (8004, healthy), kyc-vllm-coder (8005, healthy), kyc-readerlm (8083, healthy)
Alex2: kyc-llamacpp-light (8080, healthy), kyc-llamacpp-embedding (8084, healthy), kyc-crawl4ai (11235, healthy)

Decommissioned: vllm-reasoning, vllm-coder, llamacpp-chat (old versions)

## NEXT SESSION B
Copy this to start Session B:

Read /opt/kyc/docs/ops/phase-7B-revised-brief-v2.md Session B section.
Continue with Commit 12 (LiteLLM config switch).
Protocol: same as before, atomic commits, mandatory pause after Commit 12.
```

Exit Session A cleanly. **DO NOT start Commit 12.**

---

### SESSION B (Switch + Validate) — ~1.5 hours

**🚨 MANDATORY 5-MIN HUMAN REVIEW BEFORE COMMIT 12**

**Commit 12: `refactor(litellm): switch aliases to new models + MANDATORY 5-MIN MONITOR`**

> 🔧 **Modified under Option A (2026-04-21)** — `heavy` alias is left at its
> existing endpoint (no port-8004 service exists). Only `coder`, `light`,
> `embedding` switch.

```yaml
# In litellm_config.yaml, update model_list:
model_list:
  # heavy: UNCHANGED under Option A — keep current api_base pointing at the
  # existing reasoning service (sakamakismile NVFP4). Do not touch this entry.

  - model_name: coder
    litellm_params:
      model: openai/coder
      api_base: http://10.200.0.1:8005/v1  # new Alex1 port (kyc-vllm-coder-new)
      api_key: dummy

  - model_name: light
    litellm_params:
      model: openai/light
      api_base: http://10.200.0.2:8080/v1  # Alex2, new container (kyc-llamacpp-light)
      api_key: dummy

  - model_name: embedding
    litellm_params:
      model: openai/embedding
      api_base: http://10.200.0.2:8084/v1  # Alex2, new (kyc-llamacpp-embedding)
      api_key: dummy
```

```bash
# Apply LiteLLM config (reload, no restart needed)
docker compose exec litellm-proxy curl -X POST http://localhost:4000/config/reload \
  -H "Authorization: Bearer $LITELLM_MASTER_KEY"

# Restart telegram-bot so it picks up any config changes
docker compose restart telegram-bot
sleep 15  # Telegram polling lock release

# Create PAUSE file for human review
cat > logs/PAUSE-HUMAN-REVIEW-commit-12.txt << 'EOF'
Traffic switch complete. Auto-routing through LiteLLM now points to new models.

REQUIRED HUMAN VERIFICATION (5 minutes):
1. Send test message to Telegram bot
2. Confirm response is sensible
3. Check `docker logs -f kyc-telegram-bot-1` for errors
4. Check Grafana/metrics for error rate spike

If all GREEN → Claude Code can proceed with Commit 13.
If ANY RED → manual rollback via:
  - Revert litellm_config.yaml to previous
  - docker compose exec litellm-proxy curl -X POST http://localhost:4000/config/reload

Timestamp: $(date -Iseconds)
EOF
```

**Claude Code MUST:**
1. Write PAUSE file
2. Wait for file `logs/PAUSE-HUMAN-APPROVED.txt` to exist before proceeding
3. If 60 minutes pass without approval file → STOP, write extended report

**User (human) action:** After verifying bot works, create approval file:
```bash
echo "approved by user at $(date -Iseconds)" > /opt/kyc/logs/PAUSE-HUMAN-APPROVED.txt
```

**Commit 13: `test(eval): Phase 6A eval rerun on new model stack`**

```bash
# Run existing Phase 6A eval framework
cd /opt/kyc
make eval-phase-6a

# Expected output: accuracy score, format similar to:
#   baseline: 70% (pre-Phase-7B, old models)
#   new:     XX% (with uncensored HauhauCS + huihui)

# Capture results
cp eval/results/phase-6a-latest.json logs/phase-7B-eval-results.json

# Analysis:
# If accuracy drop ≤ 5pp: PASS, continue to Commit 14
# If accuracy drop > 5pp: write PAUSE-HUMAN-REVIEW-eval.txt, STOP
```

**Acceptance branch logic:**
- Drop ≤ 5pp: proceed to Commit 14
- Drop > 5pp: write `logs/PAUSE-HUMAN-REVIEW-eval.txt` with details, STOP (do NOT auto-rollback; let human decide)

**Commit 14: `docs(models): Phase 7B complete report + decommission notes`**

```bash
cat > logs/phase-7B-complete.md << 'EOF'
# Phase 7B Complete Report

## Summary
Full migration to uncensored stack with KV offload.

## Commits (14 total)
[List with SHAs]

## Metrics
- make test-all: 399 → ??? 
- Phase 6A eval: 70% → ???
- VRAM Alex1: 83/96 GB with KV swap
- VRAM Alex2: 17/24 GB

## Known issues
[...]

## Decommissioned
- kus-reasoning (old Qwen3.6 NVFP4)
- kus-coder (old Qwen3-Coder FP8 censored)
- kyc-llamacpp-chat (old Qwen3.6 Heretic)

## Volumes/images kept 7 days for rollback
- [list preserved items]

## Next: Phase 7C (auto-routing with bge-m3-zeroshot)
EOF

# Update README with new architecture
# Update .env.example
# Push Grafana dashboard updates
```

**Acceptance:** Report written, all docs updated, Phase 7B formally closed.

---

## 🛡️ Autonomous execution rules (strict for autopilot)

### Forbidden zones — NEVER touch
- `events/`, `mcp/`, `multimodal/`, `temporal/` (TODO scaffolds)
- `tools/sandbox.py`, `tools/voice.py` (dormant)
- `kyc-api-blue-1`, `kyc-api-green-1` (**USER'S personal Ubuntu auto-update system, NOT KYCAI**)
- `kyc-readerlm` (Phase 7A, keep running)
- `kyc-crawl4ai` (Phase 7A, keep running)
- `kus-searxng`, `kyc-redis`, `kyc-litellm-db-1`, `kyc-litellm-proxy-1` (core infra)
- `kyc_hf_cache` on Alex1 (Alex1 cache, actively used by new vllms after redirect)
- `master` branch in git (only work on `phase-7-work` branch)

### Automatic rollback triggers
Trigger any of these → immediate rollback + STOP:
- `make test-all` RED after 3 fix attempts → `git reset --hard HEAD~1`
- OOM on vLLM deploy → `docker compose down <new-service>`, STOP
- New model won't start after 10 minutes → check logs, investigate, if unclear STOP
- Disk full on either server → STOP, write report
- Any service that was supposed to stay running becomes unhealthy → STOP

### Escalation conditions (STOP even with tests green)
- Phase 7B Commit 12 (traffic switch) — always 5-min PAUSE for human
- Phase 7B Commit 13 (eval) — if accuracy drop > 5pp, PAUSE for human
- Any unexpected diff pattern (binary files, >50 files changed) → STOP
- kyc-api-blue/green touched accidentally → immediate rollback
- Session A end (after Commit 11) — always write HANDOFF and STOP

### Context budget management
- If context runs low mid-session → STOP at the next commit boundary
- Write `logs/phase-7B-HANDOFF-unexpected.md` with exact resume command
- Never mid-commit stop; always finish current commit first

---

## 📝 Start command for Claude Code (autopilot-optimized)

```
Read /opt/kyc/docs/ops/phase-7B-revised-brief-v2.md

Execute Phase 7B autonomously as per brief.

Pre-flight (MANDATORY):
1. Verify on phase-7-work branch: git status, git log -1 (must be 684da07)
2. Verify recovery anchor exists: git branch | grep recovery-point-before-phase-7
3. Verify make test-all: 399 passed 3 skipped
4. Verify Phase 7A services healthy: 
   - kyc-crawl4ai (Alex2, port 11235)
   - kyc-readerlm (Alex1, port 8083)
5. Verify baseline services intact:
   - kyc-telegram-bot-1, kyc-litellm-proxy-1, kyc-redis, kyc-postgres
   - kus-searxng
6. Initialize logs/phase-7B-progress.log

If ANY pre-flight check fails → STOP, write report.

Then execute Session A (Commits 1-11) in strict order.

After Commit 11 → MUST STOP and write logs/phase-7B-session-A-complete.md.
NEVER proceed to Commit 12 in same session as Commit 11.

Protocol rules (ABSOLUTE):
- Never force-push
- Never push to master branch during Phase 7
- Never touch kyc-api-blue-1 / kyc-api-green-1 (USER's personal auto-update system)
- Never skip make test-all
- Never deploy over production ports — always new ports (8004, 8005, 8080-new, 8084)
- Commit 6-8 will cause LLM downtime; this is expected and accepted
- Commit 9-11 deploy new models; if any fails, STOP (do NOT decom more)

Atomic commits only. One concern per commit.

Each commit:
1. Plan (what spec says, confirm understanding)
2. Implement
3. make test-all (must be green, 3 fix attempts max, then rollback+STOP)
4. Smoke test (for infra commits)
5. Conventional commit message
6. Log to phase-7B-progress.log

Forbidden zones: events/, mcp/, multimodal/, temporal/, 
tools/sandbox.py, tools/voice.py, kyc-api-blue-1, kyc-api-green-1, 
master branch.

Recovery anchor: recovery-point-before-phase-7 (immutable, never delete).

Begin pre-flight now.
```

---

## 🎬 User action timeline

### Now (user)
1. Save this file as `/opt/kyc/docs/ops/phase-7B-revised-brief-v2.md`
2. Commit to phase-7-work branch (optional but clean):
   ```bash
   cd /opt/kyc
   git checkout phase-7-work
   git add docs/ops/phase-7B-revised-brief-v2.md
   git commit -m "docs(ops): Phase 7B revised brief v2 with KV offload strategy"
   ```
3. Open NEW Claude Code session in VS Code
4. Paste Start command (above between triple backticks)

### During Session A (user, mostly waiting)
- Monitor `tail -f /opt/kyc/logs/phase-7B-progress.log`
- Optional: `watch -n 10 nvidia-smi` on Alex1 and Alex2
- Don't touch project files

### Expected downtime window
- Between Commit 8 (last decom) and Commit 11 (all new deployed): ~15-30 min
- User should expect "Model unavailable" in Telegram during this window

### After Session A completes
1. Claude Code writes `logs/phase-7B-session-A-complete.md`
2. User reads report
3. User tests Telegram bot with 3-5 messages (verify basic functionality)
4. Start NEW Claude Code session for Session B using resume command in HANDOFF

### After Commit 12 PAUSE
1. Claude Code writes `logs/PAUSE-HUMAN-REVIEW-commit-12.txt`
2. User verifies bot works with new models (Telegram smoke test)
3. User creates approval file: 
   ```bash
   echo "approved $(date -Iseconds)" > /opt/kyc/logs/PAUSE-HUMAN-APPROVED.txt
   ```
4. Claude Code proceeds to Commit 13

### After Commit 14 (Phase 7B done)
- `phase-7B-complete.md` report written
- User reviews Phase 6A eval results
- Decide: proceed to Phase 7C or pause

---

## 💾 Bail-out instructions

If ANYTHING goes critically wrong at any point:

### Emergency rollback to pre-Phase-7 state
```bash
cd /opt/kyc

# Stop Claude Code (Ctrl+C in VS Code panel)

# Checkout recovery anchor
git checkout recovery-point-before-phase-7

# Recreate old services (if decom already done)
# This requires knowing what was removed — check logs/phase-7B-progress.log
# Old models still in /data/models/ if not explicitly deleted

# For Alex1:
docker compose up -d vllm-reasoning vllm-coder  # if compose file still has these

# For Alex2:
ssh alex2 'docker compose -f /data/kyc/deployment/alex2/docker-compose.alex2.yml up -d llamacpp-chat'

# Restart bot
docker compose restart telegram-bot

# Verify
make test-all
# Should be 399 passed 3 skipped (Phase 7A) or 382 passed (pre-Phase 7)
```

### Partial rollback (keep Phase 7B-Prep and Download, revert Deploy)
```bash
# If Deploy failed but Prep + Download succeeded, reset to Commit 5
git reset --hard <SHA-of-commit-5-download-alex2>

# Manually restart old services as above
```

---

## ✅ Success criteria for Phase 7B complete

All must be TRUE:

- [ ] 14 commits landed on phase-7-work branch, all tests green throughout
- [ ] 3 old models decommissioned (reasoning, coder, chat old)
- [ ] 4 new models deployed and healthy (heavy, coder, light, embedding)
- [ ] KV offload verified working (--swap-space active in vLLM configs)
- [ ] ReaderLM still healthy (unchanged from Phase 7A)
- [ ] Crawl4AI still healthy (unchanged from Phase 7A)
- [ ] kyc-api-blue-1, kyc-api-green-1 UNTOUCHED (user's auto-update system preserved)
- [ ] Phase 6A eval rerun: accuracy drop ≤ 5pp (or human-approved if more)
- [ ] Telegram bot smoke test: 3 types of queries (chat, reasoning, code) → 3 different models via LiteLLM aliases
- [ ] VRAM usage verified: Alex1 ~83/96 GB, Alex2 ~17/24 GB
- [ ] No master branch commits during Phase 7
- [ ] `logs/phase-7B-complete.md` written
- [ ] Recovery anchor `recovery-point-before-phase-7` still exists (immutable)

---

**End of Phase 7B Revised Brief v2.**

Next phase: Phase 7C (auto-routing with bge-m3-zeroshot-v2.0) — separate brief to be written after Phase 7B success.
