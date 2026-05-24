# KycAI · CLAUDE.md

Instructions for Claude Code when working on this repo.

## Where you are

You're connected to **Alex1 (server1-alex1)** directly; **Alex2 (server2)** is
reachable via `ssh alex2` with key auth. Private link between them:
`10.200.0.1 ↔ 10.200.0.2` (Alex1 ↔ Alex2) over `eno1` / `enp7s0`.

Repo root: `/data/projects/kyc/` (alias `/opt/kyc` symlinks here).

## What this runs

A 3-model LLM platform behind a Telegram bot, deployed and live in
integration mode (standalone `deployment/alex1/` bundle was removed in tag
`pre-refactor-20260419` after consolidation). The live architecture:

| Role | Where | Model | Backend | VRAM |
|---|---|---|---|---|
| Reasoning | Alex1 | `sakamakismile/Huihui-Qwen3.6-35B-A3B-abliterated-NVFP4` | vLLM cu130-nightly | 29 GB |
| Coder | Alex1 | `Qwen/Qwen3-Coder-30B-A3B-Instruct-FP8` (official FP8) | vLLM cu130-nightly | 32 GB |
| Chat | Alex2 | `Youssofal/Qwen3.6-35B-A3B-Abliterated-Heretic-GGUF` Q4_K_M | llama.cpp ROCm | 20 GB |

Total: ~ 61 GB / 96 GB on Alex1 Blackwell + 20 GB / 24 GB on Alex2 RDNA3.

Routing: `kycai` virtual model → 5-signal complexity router
([`deployment/litellm/complexity_router.py`](deployment/litellm/complexity_router.py))
with rule-based **DESIGN**/**ANALYZE** overrides before score-based scoring.
Tiers map to `kus-chat` / `kus-reasoning` / `kus-coder`.

Explicit user entry points (Telegram commands, not gated by the router):
`/ask` (auto), `/code` (force coder, streaming), `/think` (force reasoning
with `<think>` block surfaced).

## Hardware

### Alex1 (NVIDIA Blackwell)

- AMD EPYC 9334 (32c), 436 GiB RAM
- **NVIDIA RTX PRO 6000 Blackwell 96 GB** (sm_120, driver 580.126.09)
- `/` is now 1.74 TiB on LVM (was 98 GB, grew via lvextend in Phase 0)
- `/data` — 11 TB dedicated, holds `kyc_hf_cache` Docker volume (~194 GB models)
- Models live in the `kyc_hf_cache` named Docker volume, **not** a bind mount

### Alex2 (AMD ROCm)

- Intel i9-14900KS, 61 GiB RAM
- **AMD Radeon RX 7900 XTX 24 GB** (gfx1100, ROCm 7.2)
- llama.cpp chat running with `-ngl 35 -c 16384 --parallel 2` — full ngl=999
  caused OOM on this card's 21.4 GB usable.

## Operational rules

1. **Always plan first** for any expensive operation (disk format, 60+ GB
   downloads, long-running quantization). Show the plan, get confirmation,
   then act. Never `docker system prune -af` without inventory.

2. **Long ops go to tmux/nohup/background** — never in the foreground where a
   session disconnect loses work. The Bash `run_in_background` flag handles this.

3. **Alex2 access** — `ssh alex2 "cmd"` for commands, `rsync -avP ... alex2:/path`
   for copies. Alex2 bundle dir is `/data/kyc/deployment/` (not `~/kycai-*`).

4. **Do not break what works.** The existing 19 `kyc-*` containers on Alex1
   form the production KycAI stack (bot + postgres + redis + kafka + vault +
   api-blue/green + monitoring + LLM). Restart one service at a time; verify
   health before moving on. `docker compose` without args works — `.env` sets
   `COMPOSE_FILE` + `COMPOSE_PROJECT_NAME`.

5. **Bind-mount inode trap.** Editor tools (Edit/Write) do atomic writes via
   rename, which creates a new inode. Docker bind mounts cache the *original*
   inode, so edits to files like `litellm-config.yaml` or
   `deployment/litellm/complexity_router.py` won't be visible to the container
   until it's `docker compose up -d --force-recreate <service>`. Not a restart —
   a recreate.

6. **Verify after each step** — `docker compose ps`, `nvidia-smi`, `curl /health`
   as appropriate. Don't chain expensive next steps on untested assumptions.

## Canonical paths

```
/data/projects/kyc/                 ← repo root
├── .env                            ← CANONICAL env (shadow deployment/.env deleted)
├── docker-compose.yml              ← canonical compose (19 services)
├── docker-compose.models.v2.yml    ← 3-model LLM overlay (vllm-reasoning, vllm-coder, litellm-proxy overrides)
├── litellm-config.yaml             ← LIVE mount → kyc-litellm-proxy-1:/app/config.yaml
├── src/kycai/llm/sampling.py     ← CANONICAL sampling profiles (imported by lite_client.py)
├── deployment/litellm/complexity_router.py  ← LIVE mount → litellm-proxy (hook)
├── deployment/litellm/pre_call_hook.py      ← LIVE mount → litellm-proxy (callback)
├── deployment/scripts/             ← one-time bootstrap scripts (see deployment/scripts/README.md)
├── scripts/                        ← day-2 ops tooling (see scripts/README.md)
└── docs/                           ← architecture, product, ops, security

/data/models/backups/pre-refactor-20260419/
    └── ROLLBACK.md                 ← full rollback procedure to baseline

On Alex2:
/data/kyc/deployment/alex2/         ← docker-compose.alex2.yml + Dockerfile.llamacpp
/data/kyc/models/gguf/              ← GGUF model file (Qwen3.6-35B-A3B-Abliterated-Heretic-Q4_K_M.gguf, 20 GB)
```

## Sampling

Source of truth: [`src/kycai/llm/sampling.py`](src/kycai/llm/sampling.py)
(Python dataclasses, imported by `kycai.llm.lite_client`). Values match
official Qwen3.6 / Qwen3-Coder model cards:

- **Chat** (non-thinking): `T=0.7, top_p=0.8, top_k=20, pp=1.5`
- **Reasoning** (thinking): `T=1.0, top_p=0.95, top_k=20, pp=1.5, enable_thinking=true, preserve_thinking=true`
- **Coder**: `T=0.7, top_p=0.8, top_k=20, rp=1.05`

Do not override `temperature` / `top_p` ad-hoc in handlers.

## Routing

Rule-based tier overrides run **before** score-based classification (see
`deployment/litellm/complexity_router.py`):

- `code_presence > 0.3` → `kus-coder` (CODE)
- `design_count >= 1` → `kus-reasoning` (REASONING) — `спроектируй / design / architect …`
- `analyze_count >= 1` → `kus-reasoning` (COMPLEX) — `объясни / прованализируй / prove / compare …`
- else score-based: SIMPLE < 0.10 → MEDIUM < 0.25 → COMPLEX < 0.50 → REASONING

Weights: `code 0.30, reasoning 0.35, tech 0.20, tokens 0.10, simple -0.05`
(rebalanced 2026-04-19; `REFACTOR_AUDIT.md §2.2` for context).

**5/5 reference test cases pass** — run them via the embedded `__main__`:
```bash
docker exec kyc-litellm-proxy-1 python3 /app/complexity_router.py
```

## MTP — DO NOT re-enable without measurement

MTP speculative decoding was **disabled** on vllm-reasoning
(commit removed `--speculative-config` + `--no-enable-prefix-caching`,
added `--enable-prefix-caching`). Reason: measured 0% acceptance over
5030 drafts / 10060 draft tokens. The NVFP4 variant of
`Huihui-Qwen3.6-35B-A3B-abliterated` seems to not preserve the MTP
prediction head after quantization. If you think MTP should be on again,
measure first via `curl /metrics | grep spec_decode` — require >50%
acceptance to justify.

## Hard NOs

- ❌ Abliterated models without disclaimer — they have no safety filter.
  The active stack IS abliterated (kus-reasoning + kus-chat); any user-facing
  surface must either have an explicit disclaimer OR a content filter (the
  latter is planned but not implemented yet — see `docs/product/`).
- ❌ Commit `.env` files or any secret material. `.env.example` is the schema.
- ❌ `docker system prune -af` without first inventorying volumes — the
  `kyc_hf_cache` (194 GB models) and `kyc_pg_data` (production app DB) would
  be catastrophic losses.
- ❌ Format a disk without UUID verification (`lsblk`, `blkid`). Phase 0.2
  protocol in `deployment/docs/DEPLOY_GUIDE.md` requires it.
- ❌ Change sampling **in the vLLM compose command line** — edit
  `src/kycai/llm/sampling.py` or `litellm-config.yaml` instead. Server-side
  defaults are intentionally absent so request-side wins.
- ❌ Re-enable MTP without measuring acceptance (see above).
- ❌ Force-push to `main`/`master` branches. The working branch today is
  `refactor/post-deployment-cleanup`.

## Git

- **Baseline tag**: `pre-refactor-20260419` — full snapshot of the state
  after integration, before Phase 2/3 cleanup.
- **Phase 3 tag**: `phase3-cn1-after` — after 4-file compose collapse.
- **Branch**: `refactor/post-deployment-cleanup`.
- **Rollback** procedure: `/data/models/backups/pre-refactor-20260419/ROLLBACK.md`.

Commits are per-task, small, traceable. `REFACTOR_AUDIT.md` tracks what's
done and what's deferred.

## Slash commands / subagents (Claude Code)

Live in [`deployment/.claude/commands/`](deployment/.claude/commands/) and
[`deployment/.claude/agents/`](deployment/.claude/agents/):

- `/healthcheck` — quick health check of all components (uses canonical `.env`)
- `/warmup` — JIT kernel warmup + small inference on all 3 models
- `/prefetch-models` — HF download orchestration
- `/quantize-coder` — historical: FP8 quantization of abliterated coder BF16
  (unused since switch to official Qwen FP8; kept for reference)
- `alex1-operator` subagent — docker / nvidia-smi / vLLM ops on Alex1
- `alex2-operator` subagent — SSH-only ops on Alex2 (rocminfo, llama.cpp)

The `/deploy-alex1` and `/deploy-alex2` slash commands were removed with the
standalone bundle in Phase 2 — the operational flow is now bare
`docker compose up -d`.

## Further reading

- [`README.md`](README.md) — user-facing project overview
- [`REFACTOR_AUDIT.md`](REFACTOR_AUDIT.md) — Phase 1 audit snapshot (2026-04-19)
- [`deployment/docs/DEPLOY_GUIDE.md`](deployment/docs/DEPLOY_GUIDE.md) — full bootstrap narrative for new-machine installs (Phase 0–6)
- [`docs/ops/`](docs/ops/) — production runbooks (DR, SLO, chaos, monitoring)
- [`docs/architecture/`](docs/architecture/) — design docs (event-driven, K8s/Helm, OpenWebUI, remote-70B)
