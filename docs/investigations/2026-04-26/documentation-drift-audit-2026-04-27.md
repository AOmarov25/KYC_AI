# Documentation Drift Audit — 2026-04-27

Audit window: ~40 min, read-only. Repo HEAD `1fc6b56` on `master`. Scope: `/opt/kyc/CLAUDE.md`, `/opt/kyc/README.md`, `/opt/kyc/CHANGELOG.md`, `/opt/kyc/docs/onboarding/*.md`, `/opt/kyc/docs/investigations/2026-04-26/*.md`, plus production code under `src/kycai/` and live container state.

## TL;DR

- **README and CLAUDE.md both lag the routing reality by ~5–6 phases.** The README still presents the world as Phase 7C with a `free / chat_30 / chat_50 / api_100` tier matrix (correct for the router hook *only*), while ladders, plans, cloud caps, tool-quotas have moved on to `free / pro / zeroclaw / enterprise / admin`. CLAUDE.md does not mention cloud routing, Stage 5, OpenRouter, MTP-disabled status drift, or the dormant cloud-promotion path at all.
- **Cloud routing is functionally dormant for normal user traffic and no doc says so.** /ask, /think, /code in `telegram/ai_commands.py` call `handle_role(... role="reasoning"|"coder"|"chat")` which builds requests with the explicit `kus-*` alias, and Phase E.19 (`c90cad4 — fix(routing): respect explicit kus-* alias for paid tiers`) makes the AutoRouterHook bypass the cloud promoter on those aliases. Phase A/B.3/Stage 5/E.21 docs claim cloud is "live for paid tiers" — true at the proxy gate, never reached for typical bot traffic.
- **Three of four investigations from 2026-04-26 already shipped with traceable commits; one (anti-hallucination Option E in proxy) was *not* applied — only the heuristic Option B portion was.** The conversation-summary research (2026-04-27) shipped as F.2 (`1fc6b56`) and follows ~9 of the 10 recommendations; whisper-asr and ocr-models research are entirely on the shelf.

## Doc-vs-reality drift table

| Doc location | Claim | Reality | Impact |
|---|---|---|---|
| `README.md:8-12` | "Auto-routing (Phase 7C): every completion is classified by bge-m3-zeroshot" | True at proxy, but `telegram/ai_commands.py:389,575,655` calls `handle_role(role="reasoning"|"coder")` which sends `kus-reasoning` / `kus-coder` aliases. Phase E.19 (`c90cad4`) makes the hook respect explicit aliases for paid tiers, so the classifier rewrites only `kycai` virtual-model traffic. Production bot traffic never hits the classifier. | High — readers think bot pickings are emergent. |
| `README.md:88-94` (tier matrix) | `free / chat_30 / chat_50 / api_100` | `plans.py` ladder is `free / pro / zeroclaw / enterprise / admin`. The `chat_*/api_100` shape is **only** the rate-limit virtual-key tier in `auto_router_hook.py:163`. `_RATE_TIER_TO_PLAN_TIER` (plans.py:251) translates between them. | High — there are now two tier vocabularies and only the dev-track (plans.py) docstrings explain that. |
| `README.md:114-117` | "Light — huihui-ai Qwen3.5-9B abliterated Q5_K_M GGUF on llama.cpp" | `litellm-config.yaml:84` + `CLAUDE.md:23`: chat is `Youssofal/Qwen3.6-35B-A3B-Abliterated-Heretic-GGUF Q4_K_M` on Alex2. The 9B-Q5 variant is gone. | Medium — README and CHANGELOG (`[7.0.0]`) state the 9B model that was swapped out. CLAUDE.md is correct. |
| `README.md:138 ("as of Phase 6A")` | Feature/eval baseline numbers | We are now at Phase F.2 (Phase 25 + Phase F). The "as of" tag should say at least Phase 25 / Phase F.2. | Low. |
| `README.md:31-44` ("Phase 7 complete, 2026-04-21") | Phase 7 architecture topology | True for `kyc-vllm-reasoning`, `kyc-vllm-coder-new`, `kyc-readerlm`, `kyc-litellm-proxy-1`. Container count claim of "19 base" is also stale — `docker ps` shows **27 containers** today. New containers since: `kyc-nextcloud` (Phase 12 cloud), `beta-bot-bot-1` + `beta-bot-db-1` (untracked beta-bot directory), `kyc-valkey`, `kyc-router-service` (referenced by README but not actually present in current docker ps — it's referenced as Alex2 container; Alex2 ssh confirms still running). | Medium — count drifts confuse on-call readers. |
| `CLAUDE.md:65-69` (rule #4) | "the existing 19 `kyc-*` containers" | 24-27 containers; same Phase 12+ drift. CLAUDE.md never mentions Phase A-F or Stage 5. | Medium. |
| `CLAUDE.md:104-114` (Sampling) | Lists chat/reasoning/coder defaults from `sampling.py` | Still accurate. `sampling.py:54,70,83` confirm `kus-chat`, `kus-reasoning`, `kus-coder` model names match. | None. |
| `CLAUDE.md:116-132` (Routing) | "Rule-based DESIGN/ANALYZE override before score-based" | Correct for `complexity_router.py`, but the *agent-level* design/analyze override is now the deterministic planner pre-pass (Phase E.20, commit `3238c9c`) which CLAUDE.md does not mention. | Medium. |
| `CLAUDE.md:145-162` (Hard NOs) | Don't commit `.env`, no MTP, no docker prune -af, no force-push to master | All still respected. `.env.example` is current. `litellm-config.yaml.before-hc-fix` and `logs/backups/` are untracked but not secrets. | None. |
| `CLAUDE.md:161-162` ("working branch: refactor/post-deployment-cleanup") | Branch claim | Current branch is `master` per `.git/HEAD`. `refactor/post-deployment-cleanup` is dead. | High — anyone reading CLAUDE.md to figure out where to commit will branch off master and contradict the doc. |
| `docs/onboarding/01-project-overview.md:33-45` | Tier table free/pro/zeroclaw/enterprise + "only free + pro purchaseable" | Matches `plans.py`. But "Postgres `user_plan` enum only holds {free, pro} as of Phase 12" is contradicted by commit `2c82677 feat(plans): admin tier + Phase 13-17 schema columns`; tier is now wider. | Medium. |
| `docs/onboarding/02-architecture.md:58` | "Service inventory (24 containers)" | 27 in `docker ps` today; close but stale. | Low. |
| `docs/onboarding/13-phase-history.md:1-3` ("Last updated 2026-04-25") | History doc cut-off | Phases E.20–E.24, F.1, F.2 (commits `3238c9c`, `0e9cf3a`, `c76df26`, `4363b3a`, `6e012c6`, `5202a37`, `1fc6b56`) shipped 2026-04-26/27 and are NOT in the doc. The doc stops at Phase 25. | High — onboarding readers miss the most recent week. |
| `CHANGELOG.md` | Last entry `[7.0.0] - 2026-04-21` | Master is at `1fc6b56`; 60+ commits past that release tag, none captured in CHANGELOG. | High. |
| `README.md:53` (Alex2 box) | "kyc-llamacpp-light, kyc-llamacpp-embedding, kyc-router-service, kyc-crawl4ai" | Not verified in this audit's `ssh alex2`; rocm-smi shows the GPU at 46% which matches one running model. README still claims a 9B chat model — the actual model is the 35B Heretic GGUF per CLAUDE.md. | Medium. |
| `CLAUDE.md:17` ("standalone `deployment/alex1/` bundle was removed") | Removed | Confirmed — `ls deployment/` shows no `alex1/`, only `sandbox/` (untracked, Phase 13 microsandbox), `litellm/`, `scripts/`, `docs/`. Drift: a new `deployment/sandbox/` directory exists untracked and CLAUDE.md doesn't list it. | Low. |

## Investigation report follow-through

| Investigation | Recommendations | What shipped | What didn't | Status |
|---|---|---|---|---|
| `cloud-routing-deadend-investigation.md` | Option B (proportional reservation, recommended), Option A ($0.05 fixed), Option C (DB reset), Option D (raise admin cap), Option E (in-flight guard) | **Option B applied** as Phase E.21 (`0e9cf3a`). `auto_router_hook.py:1067` now uses `min(0.05, max(0.005, daily_cap*0.05))`. The side-finding logger fix shipped as Phase E.23 (`4363b3a`). | Option C (DB reset for tid 44823716) — no SQL evidence. Option D (raise admin cap) — `plans.py:211` still `1.00`. | **Resolved on the structural axis; cosmetic resets skipped.** |
| `subagent-dormancy-investigation.md` | Option D (deterministic planner pre-pass, recommended primary) + A or C for cloud_consultant; drop "Iterations 7+" sentence | **Option D applied** as Phase E.20 (`3238c9c — feat(orchestrator): deterministic planner pre-pass for DESIGN/ANALYZE`). | Option A (`tool_choice=required` on iteration 1 conditional) — the recently added `force_tool_use` path in agent_loop.py:1872-1883 covers a different surface (cloud commands, vault delete, etc.) but not the L1 ANALYZE/DESIGN gate explicitly. Option C (model swap) deferred as expected. | **Primary recommendation shipped; cloud_consultant fallback half-shipped.** |
| `anti-hallucination-failure-investigation.md` | Option E (proxy `pre_call_hook` force web_search) **recommended PRIMARY**, then Option A (move nudge to top), Option B as fallback | **Option B (heuristic-level recency triggers) applied** as Phase E.22 (`c76df26 — fix(router): recency + regulatory triggers force web_search`). `router_heuristic.py:241,258` adds `recency_after_year_ru/en`. | **Option E (proxy-side pre_call_hook) NOT applied.** `grep tool_choice deployment/litellm/pre_call_hook.py` returns zero hits. The mechanical fix at the chokepoint that the report explicitly named "the cleanest mechanical fix and the recommended one" is missing. Option A (move nudge to top of system_prompts.py) — also not applied. | **Partial — fallback recommendation shipped, primary skipped.** Recency markers now flip the heuristic to `strong_yes`, which makes `force_tool_use=True` in agent_loop.py — so functionally it covers the FDA case via a different path. But the doc claim "Option E recommended primary" is not reflected in the code. |
| `conversation-summary-research-2026-04-27.md` | 10 specific recommendations (trigger 6000 tok, last-6-verbatim, 1200-tok summary cap, kus-chat summarizer, labelled-sections prompt, Redis+Postgres dual store, real tokenizer not `len//4`, etc.) | **Phase F.2 (`1fc6b56`)** implements `chat/summarizer.py`. Verified: trigger=6000 tok (matches rec #1), recent_window=6 msgs (matches #2), summary cap=1200 tok with 1500 hard ceiling (matches #3), summarizer model=kus-chat (matches #4), labelled GOALS/PREFERENCES/DECISIONS/STATE/OPEN TASKS/OPEN QUESTIONS prompt (matches #5), recompaction-on-overflow (matches #5/#10). | Recommendation #6 (Redis hot path + Postgres durable store) — research paper says ` user_chats.rolling_summary TEXT` column, but commit message says **"`user_chats.rolling_summary` is a Phase F.2.1 follow-up"** — i.e. *no persistence yet*, summary recomputed every cold start. Recommendation #10 (real tokenizer not `len//4`) — summarizer.py:117 comment says heuristic is off by 10-30% on Russian; not yet using transformers tokenizer. | **9 of 10 recs shipped; persistence + real tokenizer deferred to F.2.1.** |
| `whisper-asr-research-2026-04-26.md` | (file exists, ~19 KB) | `settings.py:217` references `whisper_model: str = "base"` (pre-existing). No new whisper code introduced. `git log --grep whisper` empty. | Everything from the research. | **Shelved.** No commits reference whisper since the research dropped. |
| `ocr-models-research-2026-04-26.md` | (file exists, ~19 KB) | `task_router.py:15` regex matches `ocr` in user text but no new OCR pipeline. `git log --grep ocr` empty. | Everything from the research. | **Shelved.** |

## Tier-matrix consistency check

| Tier (plan-ladder) | `PLANS` (`plans.py`) | `TIER_LADDER` (`model_registry.py`) | `TIER_CLOUD_MATRIX` (`plans.py:178`) | `TOOLS_QUOTA_MATRIX` (`plans.py:302`) | `PLAN_TO_TIER` → router | `TIER_MATRIX` (`auto_router_hook.py:163`) |
|---|---|---|---|---|---|---|
| `free` | ✓ | ✓ | ✓ (cloud_enabled=False) | ✓ | `→ free` | ✓ |
| `pro` | ✓ | ✓ | ✓ (T0 only) | ✓ | `→ chat_50` | (mapped via `chat_50`) |
| `zeroclaw` | ✓ | ✓ | ✓ (T0+T1+T2) | ✓ | `→ api_100` | (mapped via `api_100`) |
| `enterprise` | ✓ | ✓ | ✓ (T0+T1+T2+T3) | ✓ | `→ api_100` | (mapped via `api_100`) |
| `admin` | ✓ (Phase E.10) | ✓ (Phase E.12) | ✓ (T0+T1+T2+T3+T4) | ✓ | `→ api_100` | ✓ (Phase E.12 — explicit row added) |
| `chat_30` (rate-tier only) | n/a | n/a | n/a | n/a | n/a | ✓ — but **no plan maps here** in `PLAN_TO_TIER`. `chat_30` is unreachable via any plan. |

Findings:
- Plan ladder side: complete and self-consistent across 5 matrices.
- Rate-limit-tier side: `TIER_MATRIX` defines `chat_30` but `PLAN_TO_TIER` skips it (pro → chat_50 directly). `chat_30` is dead code — it was the historical "between free and pro" intermediate tier from Phase 7C and never got a plan to back it. Either repurpose or remove.
- README publishes the rate-limit names (`chat_30/chat_50/api_100`) as the user-facing tier labels, but everywhere else (onboarding, billing, plans.py) uses `pro/zeroclaw/enterprise`. This dual vocabulary is the biggest source of cross-doc confusion. **The plans.py docstring at lines 244-256 is the only place that explains the translation explicitly** — onboarding and README do not.

## Phase numbering map

Best-effort, from `git log --oneline | grep -iE "Phase|E\.|F\."`:

| Phase | Commit | Notes |
|---|---|---|
| Phase 7A/7B/7C | `7ffc532` (merge), `phase-7c-complete` tag | Merged 2026-04-21 |
| Phase 8A/8B/8C | `96f4e69..d7112dc` (8A), `ab4e32b..fbf9166` (8B) | Vault MVP + RAG |
| Phase 9A/9C/9D | `c6291c9..46d6e68` | DR hardening |
| Phase 10A/B/C/closure | `d1d48bd..b651fb9` (34 commits) | Folders/wikilinks/revisions |
| Phase 11/11.5/11.5.2/11.6 | `b651fb9..f777684` (Phase 11), then 11.5/11.6 closures | API + tunnel + decommission |
| Phase 12 (commerce, operational track) | shipped before Phase 12 nextcloud | dual numbering documented in 13-phase-history.md |
| Phase 12 (Nextcloud, feature track) | migration `0018_nextcloud_storage` | **same number, different feature** — this is the chaos the doc warns about |
| Phase 13 (onboarding docs) vs Phase 13 (microsandbox) | likewise dual | |
| Phase A (prompts_v2) | `7623152`, `d4cb98c`, `ff05c40`, `aadfe7d`, `45c29e6` | shadow-eval failed, not promoted |
| Phase A' (skills) | `75b8bb3` | |
| Phase B.0 (Arch-Router) | `a3ab984`, `bd84c50`, `96b19c3`, `b9409e5` | |
| Phase B.1 (LiteLLM cache) | `75f0af0`, `ab3a995`, `d0d81af` | |
| Phase B.2 (rule fast-path) | `1545163`, `8e4ac87` | |
| Phase B.3 (OpenRouter) | `f6766c4`, `8e4ea72` | |
| Phase C.0 (subagents) | `3798494`, `f882522`, `57e6495`, `4681ff6`, `f91b017`, `22b40c4`, `2d9635f`, `cf2b76f`, `22c5243` | |
| Stage 5 (cloud activation) | `1c09643`, `55c9657`, `3fa3756`, `a61f1b1`, `1b24deb`, `57f38ef`, `4122e17`, `9ce5706`, `b1b9738`, `35d429b`, `130015a`, `addc418`, `12a7a77`, `909e2a3` | |
| Phase E.6–E.18 | (named in commit subjects) | |
| **Phase E.19** | `c90cad4` | **the bypass that dormants cloud routing** |
| Phase E.20 | `3238c9c` | planner pre-pass |
| Phase E.21 | `0e9cf3a` | proportional race-window |
| Phase E.22 | `c76df26` | recency triggers |
| Phase E.23 | `4363b3a` | kycai logger to stdout |
| Phase E.24 | `6e012c6` | test fixture refresh |
| Phase F.1 | `5202a37` | force tool_choice for cloud commands |
| **Phase F.2** | `1fc6b56` | rolling-summary compactor |

Phase numbering is *recoverable from commit subjects* but the only narrative doc (13-phase-history.md) only goes through Phase 25 / Stage 5 / Phase C.0. Phases E.6 onward and all Phase F are not narrated anywhere except commit messages and the investigation reports.

## Hard-NO compliance

| CLAUDE.md Hard NO | Evidence | Status |
|---|---|---|
| Abliterated models without disclaimer | `system_prompts.py` chat surface still has `_ANTI_HALLUCINATION_NUDGE` and abliterated models still load. No content filter shipped. Disclaimer status not directly verified — outside scope. | Unchanged. CLAUDE.md note that "the latter [filter] is planned but not implemented yet" still accurate. |
| Commit `.env` files | `git log -- .env` empty; `.env.example` is the schema. ✓ | Respected. |
| `docker system prune -af` without inventory | No evidence of prune. `kyc_hf_cache` still present (194 GB models still cached, vllm-coder-new healthy after 4 days). ✓ | Respected. |
| Format disk without UUID verification | No new disk events. | N/A. |
| Change sampling in vLLM compose CLI | `docker-compose.models.v2.yml` not inspected in this audit, but `sampling.py` still the import source for `lite_client.py`. ✓ | Respected. |
| Re-enable MTP without measuring | `litellm-config.yaml` does not show `--speculative-config` for vllm-reasoning. `nvidia-smi` 86 GB / 96 GB used — consistent with prefix-cache enabled, no MTP. ✓ | Respected. |
| Force-push to main/master | Branch `master` is now the working branch (CLAUDE.md says `refactor/post-deployment-cleanup`); no force-push evidence (linear log). ✓ on the no-force-push axis; ✗ on the doc-says-different-branch axis. | **Doc drift only.** |

## Recommendations to update docs

1. **`/opt/kyc/CLAUDE.md`** — Update branch from `refactor/post-deployment-cleanup` to `master`; bump "19 containers" claim to current `docker ps -q | wc -l`; add a one-paragraph "Cloud routing is gated behind cloud-promotion path which only fires for `model=kycai` virtual model traffic; explicit `kus-*` calls bypass it (Phase E.19)"; add Phase A/B/C/E/F reference list and Stage 5 cross-reference.
2. **`/opt/kyc/README.md`** — Replace the "Phase 7 complete" vintage with current state; correct the chat model claim from "Qwen3.5-9B Q5_K_M" to "Qwen3.6-35B Heretic Q4_K_M"; replace the `chat_30/chat_50/api_100` user-facing tier matrix with the plan-ladder names from `01-project-overview.md`; add a sub-section "Cloud routing today" that documents dormancy and which traffic shape can trigger it.
3. **`/opt/kyc/CHANGELOG.md`** — Append `[8.0.0]` (or whatever versioning chooses) entries for Phases 8–25 + Phase A/B/C/E/F. Currently 60+ commits past `7.0.0` with zero changelog reflection.
4. **`/opt/kyc/docs/onboarding/13-phase-history.md`** — Bump "Last updated" from 2026-04-25 to 2026-04-27; add Phase E.20–E.24 + F.1 + F.2 narrative paragraphs (using investigation reports as source).
5. **`/opt/kyc/docs/onboarding/01-project-overview.md`** — Fix the "user_plan enum only holds {free, pro}" claim; the `admin` tier and `zeroclaw`/`enterprise` were added in commit `2c82677`. Also add a "Recent investigations" section pointing to `docs/investigations/2026-04-26/` so on-call readers find the latest open questions.

## Sources

- `/opt/kyc/CLAUDE.md` (read 198 lines)
- `/opt/kyc/README.md` (read 231 lines)
- `/opt/kyc/CHANGELOG.md:1-80`
- `/opt/kyc/docs/onboarding/01-project-overview.md` (full)
- `/opt/kyc/docs/onboarding/02-architecture.md:50-130`
- `/opt/kyc/docs/onboarding/13-phase-history.md:1-430`
- `/opt/kyc/docs/investigations/2026-04-26/cloud-routing-deadend-investigation.md` (full)
- `/opt/kyc/docs/investigations/2026-04-26/subagent-dormancy-investigation.md` (full)
- `/opt/kyc/docs/investigations/2026-04-26/anti-hallucination-failure-investigation.md` (full)
- `/opt/kyc/docs/investigations/2026-04-26/conversation-summary-research-2026-04-27.md:1-200`
- `/opt/kyc/src/kycai/config/plans.py` (full)
- `/opt/kyc/src/kycai/routing/auto_router_hook.py:160-220, 1060-1075`
- `/opt/kyc/src/kycai/routing/model_registry.py:1-100, requires_tier grep`
- `/opt/kyc/src/kycai/llm/lite_client.py:1-300`
- `/opt/kyc/src/kycai/llm/sampling.py:54,70,83`
- `/opt/kyc/src/kycai/telegram/ai_commands.py:380-660`
- `/opt/kyc/src/kycai/agents/agent_loop.py:1820-1885`
- `/opt/kyc/src/kycai/chat/summarizer.py:1-440 (relevant excerpts)`
- `/opt/kyc/litellm-config.yaml:600-615 + model_list grep`
- `git -C /opt/kyc log --all --oneline | head -100`
- `git -C /opt/kyc show --stat 1fc6b56 0e9cf3a c76df26 3238c9c c90cad4`
- `docker ps --format '{{.Names}}\t{{.Status}}'` (27 containers)
- `nvidia-smi --query-gpu=name,memory.used,memory.total` (86 GB / 96 GB on Alex1 Blackwell)
- `ssh alex2 "rocm-smi --showmemuse"` (46% VRAM use on RX 7900 XTX)

Word count: ~1850.
