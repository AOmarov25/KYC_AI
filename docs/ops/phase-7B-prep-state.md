# Phase 7B Post-Cleanup State (Prep complete)

Captured 2026-04-21 ~05:54 UTC, after Commits 1+2 of Phase 7B.

## Alex1 (NVIDIA Blackwell)

- **VRAM**: 75 235 MiB used / 97 887 MiB total (~75 GB / 96 GB)
  - vllm-reasoning (PID 2324277): 40 214 MiB
  - vllm-coder     (PID 2320705): 31 048 MiB
  - kyc-readerlm:                  ~4 GB (Phase 7A, llama.cpp CUDA)
- **Disk /**: 101 GB used / 1.8 TB (6%) — plenty after orphan cleanup
- **Disk /data**: 312 GB used / 455 GB (72%)
- **Containers running**: 23 (Phase 7A baseline) — vllm-reasoning, vllm-coder,
  kyc-readerlm, telegram-bot, litellm-proxy, postgres+exporter, redis,
  searxng, vault, prometheus, grafana, loki, alertmanager, cadvisor,
  node-exporter, otel-collector, kyc-api-blue, kyc-api-green, frontend, etc.

## Alex2 (AMD ROCm RDNA3)

- **VRAM**: 18 987 773 952 B / 21 458 059 264 B (~18.9 GB / ~21.5 GB usable on the 24 GB card)
  - kyc-llamacpp-chat: ~19 GB
- **Disk /**: 39 GB used / 914 GB (5%) — ~800 GB free after Phase 7A LVM extend
- **Containers running**: 2 (kyc-llamacpp-chat, kyc-crawl4ai)

## Disk savings achieved by Prep step (Commits 1+2)

| Server | Item                                | Size   |
|--------|-------------------------------------|--------|
| Alex1  | vllm/vllm-openai:latest (image)     | 32 GB  |
| Alex1  | llama.cpp:server-cuda13 (image)     |  4 GB  |
| Alex2  | builder cache (vllm-rocm attempts)  | 22 GB  |
| Alex2  | vllm/vllm-openai-rocm:latest        | 42 GB  |
| Alex2  | volume kyc_hf_cache                 | 14 GB  |
|        | **Total reclaimed**                 | **114 GB** |

## Next: Phase 7B-Download (Commits 4-5)

- Commit 4: download HEAVY (HauhauCS Qwen3.6-35B-A3B-Uncensored-Aggressive)
  and CODER (huihui Qwen3-Coder-30B-A3B-Instruct-abliterated) to
  /data/models/heavy and /data/models/coder on Alex1 (~70 GB).
- Commit 5: download LIGHT (huihui Qwen3.5-9B abliterated GGUF Q5_K_M)
  and EMBEDDING (Qwen3-Embedding-0.6B GGUF Q8_0) to /data/models on
  Alex2 (~8 GB).
