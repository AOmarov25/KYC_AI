# LLM Stack Bootstrap Scripts

**One-time** scripts used for the initial deployment of the vLLM + LiteLLM +
llama.cpp LLM platform. Most of these should only run once per host lifetime.

> **Day-2 operational tooling** (backups, billing, SLO, perf) lives in
> [`../../scripts/`](../../scripts/README.md).

---

## Scripts

| Script | Purpose | When | Host |
|---|---|---|---|
| `alex1_mount_20tb.sh` | Format + mount a 20 TB disk at `/data/models`, create subdirs (`hf-cache/`, `vllm-cache/`, `gguf/`, `logs/`), add UUID entry to `/etc/fstab`. Asks for explicit confirmation before any `mkfs`. | Once per fresh Alex1 machine | Alex1 |
| `alex1_disk_cleanup.sh` | Safe cleanup of Docker dangling images, system logs (>7d), apt cache. Non-destructive of running containers. | As needed when `/` fills up | Alex1 |
| `alex1_move_docker_root.sh` | Move `/var/lib/docker` to the 20 TB disk (`/data/models/docker-data`), update `/etc/docker/daemon.json`, restart docker daemon. Stops all containers temporarily. | Once, if `/` is full and `alex1_disk_cleanup.sh` didn't free enough | Alex1 |
| `prefetch_models.py` | Download the 3 platform models (reasoning NVFP4 + coder FP8 + chat GGUF, ≈ 100 GB total) into the HF cache using `hf_transfer`. Resumable. | Once, or when model IDs change | Alex1 |
| `quantize_coder_fp8.py` | **HISTORICAL / unused.** Was used to quantize Huihui-Qwen3-Coder BF16 → FP8 via `llmcompressor`. Dropped in favor of the official `Qwen/Qwen3-Coder-30B-A3B-Instruct-FP8` release (see REFACTOR_AUDIT.md). Kept for reference if we ever swap back to the abliterated variant. | — | Alex1 |
| `warm_up_models.py` | Run small warmup requests to trigger JIT kernel compilation + load model weights into VRAM after container restart. | After every vLLM / llama.cpp container recreate | Alex1 (hits Alex2 via private link) |

All scripts set `KYCAI_*_URL` defaults that can be overridden via env
(see `warm_up_models.py` for the pattern).

---

## Running order for a fresh deploy

Full historical bootstrap narrative is in [`../docs/DEPLOY_GUIDE.md`](../docs/DEPLOY_GUIDE.md).
Short form:

1. `sudo bash alex1_mount_20tb.sh`                    — Phase 0.2
2. (optional) `sudo bash alex1_disk_cleanup.sh`        — Phase 0.3
3. (optional) `sudo bash alex1_move_docker_root.sh`    — Phase 0.3 variant B
4. `HF_TOKEN=... HF_HUB_ENABLE_HF_TRANSFER=1 python3 prefetch_models.py`  — Phase 2
5. ~~`python3 quantize_coder_fp8.py`~~                 — skipped (official FP8 used)
6. `python3 warm_up_models.py`                         — after each restart

For day-2 operations see [`../../scripts/README.md`](../../scripts/README.md).
