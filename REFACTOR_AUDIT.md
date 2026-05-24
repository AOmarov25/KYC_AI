# Refactor Audit Report

**Generated**: 2026-04-19 22:50 UTC
**Scope**: `/data/projects/kyc`
**Baseline tag**: `pre-refactor-20260419`
**Branch**: `refactor/post-deployment-cleanup`

---

## ⚠️ Critical findings — read first

1. **⚠️ Duplicate `_ARCH_GUARDRAILS`** definition in `src/kycai/agents/bot_agent.py:24` and `:30` — same 4-line string declared twice in a row. The second overrides the first silently. Harmless today (identical content), but signals lost-edit; easy to mistake for "two different guardrails".

2. **⚠️ `deployment/docs/DEPLOY_GUIDE.md` will mislead future operators** — prescribes `docker compose -f docker-compose.alex1.yml up -d vllm-reasoning` (lines 529, 580, 618) which **does not work** in our integration mode. The `vllm-reasoning` service lives in `docker-compose.models.v2.yml` and must be merged with `docker-compose.yml + main96 + vllm.cuda`. Following the guide will create a second (orphaned) project named `alex1` parallel to `kyc`.

3. **⚠️ `deployment/alex1/docker-compose.alex1.yml` defines a `litellm` service on port 4000** — if anyone ever runs that standalone, it will **port-conflict** with the live `kyc-litellm-proxy-1` (also `:4000`). Similarly duplicates `vllm-reasoning`/`vllm-coder` names. Not running today (we use integration compose), but a bootstrap trap.

4. **⚠️ Orphan Docker network `kus-internal`** (bridge driver, zero containers) coexists with the active `kyc_kus-internal`. Originates from an earlier test run. Safe to `docker network rm kus-internal`; not blocking but confusing in `docker network ls`.

5. **⚠️ LiteLLM config drift** — live config at `/litellm-config.yaml` (184 lines, merged 9 models incl. kycai router) vs stale `/deployment/litellm/litellm-config.yaml` (142 lines, old 4-model layout). Operators may edit the wrong one.

No security issues found. No broken migrations. No data-loss paths.

---

## 1. Project overview

### Structure

```
/data/projects/kyc/           2.9 MB code, 190 .py, 37 .yml
├── src/kycai/              9,155 LOC — 24 subpackages
│   ├── access, agents, api, billing, chat, config, crypto,
│   ├── db, events, llm, mcp, multimodal, observability,
│   ├── profile, rag, rate_limit, referrals, skills,
│   ├── telegram, temporal, tools, workspace, zeroclaw
├── tests/                    63 test files
├── deployment/               staging bundle (alex1, alex2, config, docs, scripts, litellm)
├── docs/                     architecture, billing, ops, product, security + archive
├── scripts/                  billing/capacity/deploy/dr/perf/slo
├── grafana/ prometheus/ nginx/ traefik/ alertmanager/
├── ci/ .claude/ .serena/
└── 13 docker-compose*.yml    (only 4 active in integration stack)
```

### Stack

- **Python 3.14.4** (`requires-python = ">=3.14"` — verified running in `kyc-telegram-bot-1`)
- **Framework**: FastAPI 0.115 + aiogram 3.10 + SQLAlchemy 2.0 async + asyncpg + Redis 5 + Alembic
- **LLM**: openai 1.40 (OpenAI-compat client), litellm 1.0, structlog
- **Infra**: Docker Compose, Prometheus + Grafana, Traefik, Vault (hvac)
- **Vector search**: pgvector 0.3
- **Test**: pytest 8.2, pytest-asyncio, coverage, ruff

### Sizes
- Python source: 15,735 LOC (9,155 in src/kycai)
- 63 test files
- 329 tracked files in git (post-init)
- 1.24 MB Postgres dump (kycai DB)

---

## 2. Critical findings (must-fix)

### 2.1 Duplicate `_ARCH_GUARDRAILS` in bot_agent.py
- **Location**: `src/kycai/agents/bot_agent.py:24-28` + `:30-34`
- **Impact**: Dead code indistinguishable from a missed edit. Confusing.
- **Suggested fix**: Delete the second copy.
- **Breaking change**: no
- **Effort**: S (1 min)

### 2.2 `DEPLOY_GUIDE.md` describes non-working compose commands
- **Location**: `deployment/docs/DEPLOY_GUIDE.md` — every occurrence of `docker-compose.alex1.yml`
- **Impact**: Future operator will spin up a second compose project that can't see `postgres`/`redis`/`kyc_hf_cache` volume → stack appears to start but is isolated; or crashes on port conflict for `:4000`.
- **Suggested fix**: Rewrite the "deploy" sections to target the integration stack (`docker compose -f docker-compose.yml -f docker-compose.main96.yml -f docker-compose.vllm.cuda.yml -f docker-compose.models.v2.yml --env-file .env -p kyc up -d ...`). Add a "migration from standalone bundle" section and mark the alex1 bundle as "reference only / bootstrap".
- **Breaking change**: no (doc only)
- **Effort**: M (1-2h)

### 2.3 `deployment/alex1/docker-compose.alex1.yml` is a foot-gun
- **Location**: `deployment/alex1/docker-compose.alex1.yml`
- **Impact**: Defines services (`litellm`, `vllm-reasoning`, `vllm-coder`) with names that conflict with the running stack if invoked. Uses different volume paths (`/data/models/hf-cache` bind vs `kyc_hf_cache` docker volume). A new hire running the guide will hit confusing port/name conflicts.
- **Suggested fix**: EITHER
  - **(a)** Delete it — primary compose files are now in repo root, and we have `docker-compose.models.v2.yml` as the canonical way to add new vLLM backends.
  - **(b)** Keep it for reference but rename → `docker-compose.alex1.standalone.yml.example` and add a big DO-NOT-RUN header.
- **Breaking change**: no (not used at runtime)
- **Effort**: S (5 min for (a), 15 min for (b))

### 2.4 LiteLLM config lives in two places
- **Location**: `/litellm-config.yaml` (live, 184 lines) vs `/deployment/litellm/litellm-config.yaml` (stale, 142 lines)
- **Impact**: If operator edits deployment version, changes silently don't apply (litellm-proxy bind-mounts root file via `docker-compose.models.v2.yml:174`).
- **Suggested fix**: Either (a) delete `deployment/litellm/litellm-config.yaml` OR (b) convert it to `.tpl` template with clear "source of truth is /litellm-config.yaml" header.
- **Breaking change**: no
- **Effort**: S (5 min)

### 2.5 Sampling config lives in two places (similar story)
- **Location**: `src/kycai/llm/sampling.py` (in-code, used by `lite_client.py`) vs `deployment/config/sampling_settings.py` (unused template, also defines `LLMEndpoints` with direct-IP URLs that no live code reads)
- **Impact**: Drift risk; LLMEndpoints with `10.200.0.1:8001` is not wired anywhere but looks authoritative.
- **Suggested fix**: Delete `deployment/config/sampling_settings.py` and `deployment/config/handlers_example.py` (both are pre-integration templates, now obsolete). Add a README in `deployment/config/` explaining the folder contains only prefetch/quantize artefacts.
- **Breaking change**: no
- **Effort**: S (5 min)

### 2.6 Duplicate `.env` files
- **Location**: `/.env` (canonical, 90 vars) vs `/deployment/.env` (I created this during integration; has 12 vars all subset of root)
- **Impact**: Shadow `.env` — if someone sources it, it masks root variables silently. None of the live services read it (compose pulls `/.env`).
- **Suggested fix**: Delete `deployment/.env`. Keep `deployment/.env.example` for reference.
- **Breaking change**: no
- **Effort**: S (1 min)

### 2.7 Orphan Docker network
- **Location**: Docker daemon state (`kus-internal` bridge, 0 containers)
- **Impact**: Cosmetic only; clutters `docker network ls`.
- **Suggested fix**: `docker network rm kus-internal`
- **Breaking change**: no (no containers attached)
- **Effort**: S (1 min)

---

## 3. Quality smells (nice-to-fix)

### 3.1 Dead code: 70B legacy
- 29 references to `REMOTE_70B_*` across 6 files (config/settings.py, llm/provider.py, docker-compose.yml, tests, docker-compose.70b.yml). Set to placeholder values. Feature never shipped.
- Files 100% dead: `docker-compose.70b.yml`, `tests/test_remote_70b_provider.py`
- Env vars dead: `REMOTE_70B_MODEL`, `REMOTE_70B_API_BASE`, `REMOTE_70B_API_KEY`, `REMOTE_70B_ENABLED`, `REMOTE_70B_TIMEOUT_S`
- **Effort**: M (2-3h incl. test update)

### 3.2 Dead code: legacy kus-ai-* routing
- `src/kycai/llm/provider.py` has `get_model_for_tier()` returning `kus-ai-8b`/`kus-ai-24b`/`kus-ai-70b` — all broken (backends removed in earlier session). Kept in `litellm-config.yaml` for api-blue/green compat but app-side is stale.
- `agent_server.py` at repo root references these.
- Not causing runtime failures because api-blue/green are already unhealthy for unrelated reasons.
- **Effort**: M (3-4h; need to cutover api-blue/green to the new `kycai` alias first)

### 3.3 Orphan compose files
Zero references in docs/scripts/.github/ci:
```
docker-compose.70b.yml                  (dead — 70B never shipped)
docker-compose.telegram.webhook.yml     (webhook mode, never wired end-to-end)
docker-compose.webhook.yml              (same as above?)
docker-compose.vllm.rocm.yml            (we use CUDA — Alex2 uses llama.cpp ROCm, not vLLM ROCm)
docker-compose.main96.yml               (ACTIVE but undocumented)
docker-compose.vllm.cuda.yml            (ACTIVE but undocumented)
docker-compose.models.v2.yml            (ACTIVE but undocumented)
```
Live (4) are all used in integration but **not documented anywhere** — huge onboarding smell.

### 3.4 Hardcoded infrastructure values
- `10.200.0.1` / `10.200.0.2` (private link IPs) in: `sampling_settings.py`, `warm_up_models.py`, `deployment/alex1/*`, `deployment/alex2/*` — 8 locations
- No `ALEX1_PRIVATE_IP` / `ALEX2_PRIVATE_IP` env vars. When network moves, grep-and-replace needed.
- **Effort**: M (3h to parametrise + test)

### 3.5 Tests missing for new code
- `telegram/ai_commands.py` (145 LOC) — 0 tests
- `llm/lite_client.py` (115 LOC) — 0 tests
- `llm/sampling.py` (108 LOC) — 0 tests
- `deployment/litellm/complexity_router.py` (~170 LOC after tuning) — embedded `__main__` tests pass 5/5, but not wired into pytest
- `deployment/litellm/pre_call_hook.py` — 0 tests
- **Effort**: L (1-2 days for unit + async integration)

### 3.6 Ruff not in CI
- `pyproject.toml` declares ruff config but no visible CI step. `find .github -name '*.yml'` shows dependabot only.
- **Effort**: S (1h pre-commit + CI step)

### 3.7 TODO backlog (source TZ doc)
- `docs/product/TZ-KuS-AI-Platform-v2.md` has an entire section 17 "Оставшиеся задачи (MoSCoW)" — out of scope for this refactor, but worth triaging.

---

## 4. Dead code candidates

**Confident (0 doc refs + obviously superseded)**:
| File | Why dead | Size |
|---|---|---|
| `docker-compose.70b.yml` | 70B feature never shipped, placeholder creds | ~30 lines |
| `docker-compose.telegram.webhook.yml` | webhook mode not used, polling is canonical | — |
| `docker-compose.webhook.yml` | duplicates telegram.webhook? | — |
| `docker-compose.vllm.rocm.yml` | Alex2 uses llama.cpp ROCm, not vLLM ROCm | — |
| `tests/test_remote_70b_provider.py` | tests the dead 70B provider | — |
| `deployment/config/handlers_example.py` | pre-integration sample, never imported | 116 lines |
| `deployment/config/sampling_settings.py` | superseded by `src/kycai/llm/sampling.py` | 119 lines |
| `deployment/.env` | shadow of root `.env`, unused by live services | 40 lines |

**Needs confirmation** (grep suggests unused, but may be loaded dynamically):
- `agent_server.py` (root) — separate FastAPI server; check if anything imports/runs it
- `docker-compose.chaos.yml` — 2 doc refs, might be used by CI that we're missing
- `docker-compose.stage.yml` — 3 doc refs; staging may still be live elsewhere
- `src/kycai/llm/provider.py` — if api-blue/green decommissioned, can be collapsed

---

## 5. Integration gaps — `deployment/` vs main project

### Currently active in integration mode (kyc project)
- `deployment/litellm/complexity_router.py` — mounted into kyc-litellm-proxy ✅
- `deployment/litellm/pre_call_hook.py` — mounted into kyc-litellm-proxy ✅
- `deployment/scripts/prefetch_models.py` — used manually once for 194GB HF download ✅
- `deployment/.claude/commands/healthcheck.md` — reference, extracted into baseline snapshot ✅

### Stale/redundant in `deployment/`
- `deployment/alex1/docker-compose.alex1.yml` — standalone bundle, NOT used
- `deployment/config/sampling_settings.py` — superseded
- `deployment/config/handlers_example.py` — superseded
- `deployment/litellm/litellm-config.yaml` — superseded (live config at repo root)
- `deployment/.env` — redundant

### Still authoritative in `deployment/`
- `deployment/alex2/docker-compose.alex2.yml` — Alex2 runs this verbatim
- `deployment/alex2/Dockerfile.llamacpp` — Alex2 builds from this
- `deployment/scripts/quantize_coder_fp8.py` — kept for future BF16→FP8 workflows (abliterated coder swap)
- `deployment/scripts/warm_up_models.py` — useful smoke test
- `deployment/docs/DEPLOY_GUIDE.md` — needs rewrite for integration mode (see 2.2)

**The story to codify**: `deployment/` = bootstrap bundle delivered with initial deploy. After integration, canonical configs moved to repo root and into `src/kycai/`. `deployment/` retains only Alex2 build context + bootstrap scripts + docs.

---

## 6. README / Docs gaps

### README.md (230 lines) missing
- Nothing about the new 3-model platform (`kus-reasoning`, `kus-coder`, `kus-chat`)
- No `/ask`, `/code`, `/think` command docs (new Telegram surface)
- No reference to `kycai` virtual model + complexity router
- No mention of `docker-compose.models.v2.yml` (canonical overlay for new LLM stack)
- No pointer to ROLLBACK (`/data/models/backups/pre-refactor-20260419/ROLLBACK.md`)

### Missing runbooks
- **"Swap a model"** — procedure for replacing `kus-coder` with a different FP8 variant
- **"Add a complexity signal"** — how to extend `complexity_router.py` safely + run embedded test suite
- **"Adjust sampling"** — `src/kycai/llm/sampling.py` vs `litellm-config.yaml` — two places, explain which wins
- **"Update GGUF on Alex2"** — `rsync` + compose restart dance
- **"Recreate after rollback"** — link to `ROLLBACK.md`

### Missing architecture diagram
Current layout (would make a great 1-page diagram):
```
                 ┌─────────────────────────────┐
                 │   Telegram users            │
                 └──────────────┬──────────────┘
                                │
              ┌─────────────────▼─────────────────┐
              │  kyc-telegram-bot (polling)       │
              │  /ask /code /think                │
              └─────────────────┬─────────────────┘
                                │
                   ┌────────────▼────────────┐
                   │ kyc-litellm-proxy :4000 │  ← complexity router hook
                   │  kycai alias          │
                   └─┬───────┬───────────────┘
        ┌────────────┘       │       └────────────┐
        │                    │                    │
┌───────▼─────┐   ┌──────────▼────────┐   ┌──────▼──────────┐
│ vllm-       │   │ vllm-coder        │   │ Alex2 :8003     │
│ reasoning   │   │ (Qwen3-Coder FP8) │   │ llama.cpp ROCm  │
│ (NVFP4)     │   │                   │   │ Qwen3.6 GGUF    │
│  Alex1 GPU0 │   │  Alex1 GPU0       │   │ 7900 XTX        │
└─────────────┘   └───────────────────┘   └─────────────────┘
            Alex1 Blackwell 96GB                 Alex2 RDNA3 24GB
                          └───────── 10.200.0.0/30 ─────────┘
```

### Undocumented env vars
`.env.example` has 90+ vars. Several new ones NOT in example:
- `REMOTE_CHAT_API_BASE` (needed by LiteLLM for Alex2 routing)
- `ALERTMANAGER_TELEGRAM_THREAD_ID` (referenced by alertmanager.yml now)

---

## 7. Predлагаемый план refactor

### Phase 2: Quick wins (безопасно, не меняет runtime)
| # | Task | Effort | Risk | Deps |
|---|------|-------|------|------|
| 2.1 | Remove duplicate `_ARCH_GUARDRAILS` in bot_agent.py | S | low | — |
| 2.2 | Delete `deployment/config/sampling_settings.py` + `handlers_example.py` | S | low | — |
| 2.3 | Delete `deployment/litellm/litellm-config.yaml` (stale) | S | low | — |
| 2.4 | Delete `deployment/.env` (shadow) | S | low | — |
| 2.5 | Remove orphan docker network `kus-internal` | S | low | — |
| 2.6 | Add `.gitignore` entries for `REFACTOR_AUDIT.md` (if internal) and `/tmp/dash/` | S | low | — |
| 2.7 | Commit snapshot of current `litellm-config.yaml` + `complexity_router.py` + `pre_call_hook.py` to git (not yet tracked since those are live edits) | S | low | verify |
| 2.8 | Remove `docker-compose.70b.yml` + `tests/test_remote_70b_provider.py` | S | low | 3.2 partial |
| 2.9 | Remove `docker-compose.vllm.rocm.yml`, `docker-compose.webhook.yml`, `docker-compose.telegram.webhook.yml` if confirmed unused | S | low | grep |

### Phase 3: Consolidation (требует осторожности)
| # | Task | Effort | Risk | Deps |
|---|------|-------|------|------|
| 3.1 | Rewrite `deployment/docs/DEPLOY_GUIDE.md` for integration mode + add migration note | M | low | — |
| 3.2 | Either delete `deployment/alex1/docker-compose.alex1.yml` OR rename + add warning header | S | med | 3.1 |
| 3.3 | Decommission legacy `kus-ai-8b`/`kus-ai-24b`/`kus-ai-70b` code paths — only after api-blue/green are cutover | L | med | cutover api |
| 3.4 | Parametrise Alex1/Alex2 private IPs via env (`ALEX1_PRIVATE_IP`, `ALEX2_PRIVATE_IP`) | M | low | — |
| 3.5 | README overhaul — add integration-mode quickstart, 3-model diagram, runbooks | M | low | 3.1 |
| 3.6 | Move `.claude/scheduled_tasks.lock` and other stateful files to `.gitignore` if tracked accidentally | S | low | — |

### Phase 4: Enhancement (новое)
| # | Task | Effort | Risk | Deps |
|---|------|-------|------|------|
| 4.1 | Unit tests for `complexity_router.py` (port embedded `__main__` asserts to pytest) | M | low | — |
| 4.2 | Unit tests for `lite_client.py` (mock AsyncOpenAI) | M | low | — |
| 4.3 | Integration test: bot `/ask` → LiteLLM → vllm-reasoning roundtrip (skip if stack offline) | L | med | 4.1, 4.2 |
| 4.4 | Add ruff to GitHub Actions (or equivalent) | S | low | — |
| 4.5 | Prometheus alert rules for `vllm:num_requests_running > N` and `litellm_request_total_latency p99 > K` | M | low | — |
| 4.6 | Runbook docs (swap model / add signal / recover) | M | low | 3.5 |
| 4.7 | Separate LiteLLM into its own Postgres DB (own user, own schema) — removes the shared-schema class of risk that led to the 2026-04-24 prisma wipe incident. Requires an alembic migration to relocate LiteLLM tables (or `pg_dump` the LiteLLM_* tables and restore into a new DB), updating `litellm-proxy.DATABASE_URL` + operator-visible envs, and documenting the new DB in `docs/onboarding/05-data-model.md`. Incident context: `logs/phase-b1-incident.md`. | L | med | — |

### Effort legend
- **S** = small, <1h
- **M** = medium, 1-4h
- **L** = large, 4h-2d

### Risk legend
- **low** = reversible, isolated change
- **med** = could temporarily break a component
- **high** = data loss risk or production downtime

---

## 8. Useful Claude Code skills / agents for this refactor

### Installed and directly applicable

| Skill/Agent | What for | When |
|---|---|---|
| `code-simplifier` (agent) | Removing duplicate `_ARCH_GUARDRAILS`, collapsing dead legacy code | Phase 2.1, 3.3 |
| `code-reviewer` (agent) | Review each refactor PR for regressions | After every phase |
| `test-engineer` (agent) | Scaffold unit tests for new modules | Phase 4.1-4.3 |
| `writer` (agent) | README + runbook rewriting | Phase 3.5, 4.6 |
| `debugger` (agent) | If cutover of kus-ai-* breaks something | Phase 3.3 |
| `critic` (agent) | Final plan review before execution | Before Phase 2 start |
| `graphify` (skill) | Build relationship graph of what-uses-what before deleting | Before 3.3, 4.x |
| **serena** (MCP) | Semantic code navigation — `find_references("kus-ai-8b")`, `replace_symbol_body` — big token save vs Grep+Read | All phases |
| **context7** (MCP) | Fetch current ruff/ci-action docs when wiring Phase 4.4 | Phase 4.4 |
| **claude-mem** (MCP) | Persist findings between sessions | Ongoing |

### Not installed but could help
- **ast-grep MCP** — structural code-level grep/replace (would be powerful for `REMOTE_70B_*` cleanup in 3.1)
- **pytest MCP** (if exists) — run targeted tests from MCP layer

Recommendation: **don't install anything new** for this refactor. Current set covers 100% of phases 2-4.

---

## Summary stats

| Metric | Value |
|---|---|
| Total findings | 27 |
| Critical (⚠️) | 7 |
| Quality smells | 7 |
| Dead code files | 5 confident + 4 to confirm |
| Integration gaps | 5 stale items in `deployment/` |
| Doc gaps | 6 items (README + 5 missing runbooks) |
| Phase 2 tasks | 9 × S effort |
| Phase 3 tasks | 6 mixed |
| Phase 4 tasks | 6 mixed |

**Total estimated effort** if all approved:
- Phase 2: ~2-3 hours
- Phase 3: ~1 day
- Phase 4: ~2-3 days

---

## Next step

Review this audit, mark which items to do / skip / defer. I'll wait for your
confirmation before touching any file. No code has been modified during this audit.
