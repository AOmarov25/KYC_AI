# Track 11 — Amendments, Corrections, Integration Status

**Status:** research only — amendments + current state of the art after
studying all 10 prior tracks holistically.
**Base SHA:** `f6783e5` (last research commit before this doc).
**Date:** 2026-04-23 22:30-23:30 UTC.
**Purpose:** Consolidate every factual error, stale assumption, and
revision across Tracks 00-10. Single source of truth for
"what's still accurate vs what changed." Operator asked to **fix
what we did** after we learned more.

---

## 0. Why Track 11 exists

Tracks 1-10 were written sequentially over 2026-04-23. Later tracks
discovered facts that invalidated earlier claims:

- Track 1 said "9 tools" → Track 6 found 15.
- Tracks 1-5 ignored dormant `SkillRegistry` → Track 6 revealed it.
- Track 5 recommended Arch-Router without license check → Track 10
  flagged commercial restriction → operator obtained license.
- Tracks 8-9 proposed custom code for ~80% of features → Track 10
  found them in LiteLLM + OSS → scope shrank.
- Track 3 said "no multi-agent" → Track 6 clarified: "no
  *pipelines*, but **sub-agent delegation** is different and
  recommended."
- Phase 11 shipped streaming during the same session → Tracks 4-6
  written before that need their "TODO: streaming" items removed.

Rather than edit 10 files (each ~500+ lines), this doc records the
corrections in one place. Key in-place fixes applied to Tracks 1, 5, 10
are listed in §6.

---

## 1. Timeline recap

| Time (UTC 2026-04-23) | Event |
|---|---|
| 05:45 | Session started; pre-flight check; HEAD `3075cfd` |
| 05:45-08:45 | Tracks 1-4 (4-track overnight research) |
| 08:45-09:00 | Track 0 README handoff |
| 09:00-10:30 | Track 5 — indistinguishability roadmap |
| 10:30-11:30 | Track 6 — agent catalog audit |
| 11:30-12:45 | Track 7 — dependencies + brainstorm |
| 12:45-14:30 | Track 8 — OpenRouter integration plan |
| 14:30-16:00 | Track 9 — intelligent router + decomposition |
| 16:00-17:30 | Track 10 — existing solutions market audit |
| 22:30+ | Operator acquires Arch-Router commercial license |
| 22:45 | Arch-Router-1.5B weights downloaded to `kyc_hf_cache` (2.9 GB) |
| — | **Track 11 (this doc) — consolidates corrections** |

Production state verified unchanged between all tracks. No code or
container changes yet. Only docs + one model weights download.

---

## 2. Factual corrections (authoritative)

### 2.1 Tool count

**WRONG in Tracks 1, 5:** "9 tools" / "6 vault tools."
**CORRECT per Track 6 deep audit:** **15 tools.**

- 3 web tools: `web_search`, `web_fetch`, `weather_fetch`
- 12 vault tools: `vault_list_notes`, `vault_get_note`,
  `vault_create_note`, `vault_update_note`, `vault_append_note`,
  `vault_delete_note`, `vault_search` (hybrid BM25+vector),
  `vault_move_note`, `vault_list_backlinks`,
  `vault_find_broken_links`, `vault_get_revision_history`,
  `vault_rollback_revision`

In-place correction applied to Track 1 §1.4, Track 5 §3.2.5.

### 2.2 SkillRegistry status

**WRONG in Tracks 1-5:** not mentioned.
**CORRECT per Track 6 audit:** `src/kycai/skills/loader.py` (115
lines + tests in `tests/test_skills_loader.py`) **fully implemented**
but **dormant** — no skill files on disk, no import in
`agent_loop.py` or handlers. This is the single cheapest unlock in
the codebase: ~3 days wiring + 1 day per skill file.

Effect on earlier tracks:
- Track 4 §5 "Side-by-side comparison" should note skills wiring as
  already-implemented-but-dormant.
- Track 5 §4 feature matrix: row 10 "Skills system" → **we have
  infrastructure, missing content**. Not "❌" — partial ✅.
- Track 5 §3.3 engineering estimate: -2 days (wiring already done).

### 2.3 `bot_agent.py` — legacy duplicate

**Found in Track 6 audit:** `src/kycai/agents/bot_agent.py` (163
lines) is a **legacy simpler path** parallel to `agent_loop.py`.
Its `SYSTEM_CHAT` + `SYSTEM_CODER` + `_ARCH_GUARDRAILS` are short
persona-style prompts — closer to what Track 4 proposed than
`build_system_prompt` is.

**Implication:** retire `bot_agent.py` in Phase A cleanup; mine
its persona strings as templates for `prompts_v2.py`.

### 2.4 4 routing layers (not 1)

**WRONG in Track 1:** implied one routing layer.
**CORRECT per Track 6:** **4 parallel routers in production:**

1. `intent_router.py` (keyword, legacy — bypassed)
2. `router_heuristic.py` (regex/year, used by agent_loop)
3. `complexity_router.py` (scoring — used by LiteLLM)
4. `auto_router_hook.py` → `AutoRouterHook` (LiteLLM hook — primary)

Track 8's plan correctly extends #4, but didn't clearly state
that #1 is retirable and #2-3 remain auxiliary.

### 2.5 Arch-Router licensing (now resolved)

**Tracks 5, 6, 9, 10 assumed:** Katanemo Research License required
commercial review.

**Track 10 confirmed:** license **prohibits commercial SaaS** without
separate DigitalOcean commercial license.

**2026-04-23 22:30:** operator obtained commercial license.

**Status:** Arch-Router-1.5B **approved for deployment** with
attribution requirements:

- "Built with DigitalOcean" visible in product UIs/docs
- Full license text retained in distribution
- "DigitalOcean" prefix on derivative model names (if fine-tuned)

In-place corrections applied to Track 10 §1.2 and §11.

### 2.6 Track 3 vs Track 6 — multi-agent vocabulary

**Track 3** said "no multi-agent" — meant no **pipelines** (proposer
→ critic → judge).

**Track 6** proposed **sub-agent delegation** (Claude's `Agent` tool
pattern) as **recommended**.

These do NOT contradict. "Sub-agent delegation" is about dispatching
specialised workers with restricted tool scopes + isolated context,
NOT parallel voting / debate. Track 3 specifically rejected the
latter, not the former.

**Amendment:** Track 3 §8.2 should explicitly say "See Track 6 for
sub-agent delegation pattern, which is endorsed."

### 2.7 LiteLLM native features (under-used)

**Tracks 8-9 proposed custom:** cost tracking, budgets, fallback
chains, semantic cache, guardrails.

**Track 10 discovered:** all of these are **native in LiteLLM**,
just unconfigured. 70% of Tracks 8-9 scope is YAML flips:

- `cache.type: redis-semantic` — enable semantic cache
- Virtual key `max_budget` — per-user $ cap
- `router_settings.routing_strategy: latency-based-routing`
- `guardrails:` — PII + prompt-injection
- `success_callback: ["langfuse"]` — observability

**Revised engineering estimate:** Tracks 8+9 together ~**11-15 days**
(was 17-25).

### 2.8 Tools count on Track 5 feature matrix (row 13)

**Track 5 §4:** "vault crud tools" listed as something we have.
**Accurate, but undersold**: we have 12 *distinct* tools including
hybrid search, wiki-graph queries, revision rollback. **Frontier
models have ZERO** equivalent. This row is not just "✅" — it's
"✅ we lead."

### 2.9 Streaming status

**Tracks 4 & 6 wrote:** /code streams, /ask/default don't.

**2026-04-23 04:50 (during same session, before research tracks):**
shipped Phase 11 streaming for default chat, /ask, /search
(commit `e66e194`) + duplicate-message fix (commit `3075cfd`).

**All 4 surfaces now stream token-by-token** in production.

**Amendment:** Track 4 §1 gap #6 ("heavy markdown default") still
valid, but #2 ("default handler doesn't stream") obsolete.
Track 6 §3.3 C1 Summarizer still ships as-planned.

### 2.10 Enterprise API keys already in production

**Not covered in any research track.** During same session, we:
- Migrated `user_plan` enum to include `zeroclaw` + `enterprise`
  (migration `0014_user_plan_add_tiers`, commit `54c5b71`).
- Generated and issued 2 enterprise API keys (both admins).
- Fixed `check_request_limit` / `check_token_limit` rate-limiter bug
  for enterprise tier (commit `9b95671`).

**Effect:** operator testing should use the enterprise-tier path
which has no rate limits. All Phase A/B/C rollouts should canary
on admin enterprise accounts first (per Track 4 §7.2).

### 2.11 Tailscale Funnel for public API (during session)

**Not covered.** We enabled Tailscale Funnel on `server1-alex1.tail7fb39c.ts.net`
for public access to `/api/v1/*`. api.kycai.net Cloudflare tunnel
remains 502 (operator-host offline).

**Effect:** OpenRouter cost-tracking via `cloud_call_log` (Track 8)
must also record `api_surface: tg|api-v1|funnel-direct` to
distinguish usage sources.

---

## 3. Revised roadmap — after all facts

Superseding Tracks 5 §5, 8 §9, 9 §7, 10 §13. **This is the current plan.**

### Phase A — Prompt parity + streaming polish (1 week)

**Already done** (during 04-23 session):
- ✅ Streaming for default / /ask / /search
- ✅ Enterprise tier active
- ✅ Rate-limit bug fixed

**Still to do:**
1. `prompts_v2.py` module per Track 4 §4 (feature-flagged by
   `PROMPT_REVISION=v2`). Lift persona strings from `bot_agent.py`.
2. Language-mirroring directive.
3. Tone/formatting rules.
4. Move `UNTRUSTED_NOTES_POLICY` to top of system prompt.
5. `/code` and `/think` get short system prompts (today: none).
6. Shadow eval on Phase 6A dataset.

**Total:** ~2 days code + ~1 week rollout.

### Phase A-prime — Skills activation (2 days)

**Added per Track 6 discovery + Track 11 amendment:**

1. Create `/opt/kyc/skills/` with 5 initial `.md` files:
   - `russian-writing.md`
   - `code-review.md`
   - `obsidian-workflow.md`
   - `personal-finance.md`
   - `learning-habits.md`
2. Wire `SkillRegistry` into `handlers.py` + `ai_commands.py` (env-
   flagged `SKILLS_ENABLED=false` initially).
3. Test on admin accounts → enable globally.

**Total:** ~1 day wiring + ~1 day writing skills.

### Phase B.0 — Arch-Router deployment (now unblocked)

1. `docker-compose.models.v2.yml`: add `vllm-router` service.
   - Port 8009 (new, internal only)
   - `--model katanemo/Arch-Router-1.5B`
   - `--served-model-name kus-router`
   - `--max-model-len 16384`
   - `--gpu-memory-utilization 0.05` (~4 GB)
   - Attribution comment in YAML per Katanemo license
2. `litellm-config.yaml`: add `kus-router` model_list entry.
3. Health check + latency measurement (target <500 ms p50).
4. `/docs/onboarding/` add "Built with DigitalOcean" attribution.

**Total:** ~2-3 hours.

### Phase B.1 — LiteLLM native features unlock (1 hour)

Enable features we already pay for (Track 10 §2.1):

```yaml
# Add to litellm-config.yaml
litellm_settings:
  cache:
    type: redis-semantic
    supported_call_types: ["acompletion", "completion"]
    similarity_threshold: 0.92
    ttl: 300
  callbacks: [..., "langfuse"]   # if Langfuse deployed
  # routing_strategy moved to latency-based-routing
```

Virtual key metadata addition — add `max_budget: 5.00` for enterprise,
`0.20` for pro.

**Rollback:** revert YAML → force-recreate.

### Phase B.2 — AutoRouterHook extension (2-3 days)

Track 9's Level 4 scorer + Track 8's cloud-aware tier. Env-flagged
(`ROUTER_BACKEND=bge-m3|arch-router|hybrid`, default bge-m3).

When `arch-router`: classify via `kus-router` → Arch-Router's JSON
route format → map to our category.
When `hybrid`: arch-router first; if confidence < 0.6, fallback to
bge-m3.

**Includes attribution:** routing metadata logs contain
`router_backend` label; Langfuse traces visible in admin dashboard.

### Phase B.3 — OpenRouter integration (blocked on operator action)

Pre-condition: operator creates account, buys $20 credit,
generates API key, adds `OPENROUTER_API_KEY` to `.env`.

**Then:** Track 8 §9 Steps 2-8. Reduced scope per Track 10 §13
(use LiteLLM native features).

**Total:** ~3-5 days.

### Phase C — Sub-agents (Track 6 §5 P0 + P1)

Delegation pattern (Claude-style `Agent` tool), not pipelines.

Start with Phase C.0 (P0 agents):
1. Planner — pre-hook on complex queries
2. Vault researcher — extract from agent_loop as dedicated sub-agent
3. Safety screener — pre-return filter (abliterated-model floor)

Then C.1 (P1 agents):
4. Critic — post-hook for /think + long outputs
5. Deep researcher — `/research` command
6. Fact-checker + Citation verifier

**Total:** ~3-4 weeks.

### Phase D — Multimodal + query decomposition

Track 5 §3.2.5 (vision) + Track 9 Strategy C (decomposition).
Paralleled.

**Total:** ~4-6 weeks.

### Phase E — Web UI + Artifacts + Deep Research

Track 5 §3.6 + §3.3.5. OpenWebUI activation.

**Total:** ~6-8 weeks.

---

## 4. Revised total timeline

Superseding all prior estimates:

| Phase | Prior estimate | Revised |
|---|---|---|
| A prompt parity | ~2 days + rollout | Same |
| A' skills activation | (new) | 2 days |
| B.0 Arch-Router deploy | ~1 day | ~3 hours |
| B.1 LiteLLM features | (rolled into B.0) | 1 hour |
| B.2 router extension | 2-3 days | Same |
| B.3 OpenRouter | 7-10 days | ~3-5 days |
| C sub-agents P0+P1 | 4-7 weeks | ~3-4 weeks |
| D multimodal + decomp | 4-6 weeks | Same |
| E Web UI / Artifacts | 6-8 weeks | Same |
| **Total to "MVI"** (A + A' + B.0-B.3 + C) | ~5-8 weeks | **~4-6 weeks** |
| **Total to full parity** (through E) | ~4 months | **~3.5-4 months** |

Savings driven mostly by Track 10's "don't reinvent" findings.

---

## 5. Current state — ready vs pending

### 5.1 Ready to deploy right now

| Item | Status | Blocker |
|---|---|---|
| Arch-Router-1.5B weights | ✅ downloaded (2.9 GB) | none |
| Commercial license | ✅ obtained | none |
| VRAM budget | ✅ 20 GB free on Alex1 | none |
| LiteLLM proxy | ✅ running, supports OpenRouter prefix | none |
| SkillRegistry code | ✅ implemented | missing .md files |
| Phase A prompt drafts | ✅ in Track 4 §4 | need `prompts_v2.py` |
| Streaming infra | ✅ production | none |
| Enterprise accounts | ✅ 2 admin tids | none |

### 5.2 Pending operator action

| Item | What's needed |
|---|---|
| OpenRouter activation | Account + $20 credit + API key in `.env` |
| Attribution on landing page | "Built with DigitalOcean" where user-visible (Phase B.0 completion) |
| Langfuse decision | Deploy self-host vs skip (Phase B.1) |
| Phase A shadow eval | Operator reviews Track 4 prompt drafts, approves |

### 5.3 Not ready (requires more work)

| Item | Scope |
|---|---|
| Phase C sub-agents | ~3-4 weeks code + design |
| Phase D multimodal | vision model deployment + code |
| Phase D decomposition | Track 9 Strategy C impl |
| Phase E Web UI | OpenWebUI activation + artifact pane |

---

## 6. In-place edits applied

To keep this doc DRY, here are the edits made directly in earlier
tracks:

### Track 1 (`01-current-prompts-audit.md`)
- §1.4 "Vault tools" — corrected from 6 to 12 with full list
- §8 token budget "Vault tool schemas (6 tools) | ~520" →
  "(12 tools) | ~1000"

### Track 5 (`05-indistinguishability-roadmap.md`)
- §1.1 "9 tools" → "15 tools (web × 3, weather, vault × 12 — per
  Track 6 full inventory; earlier claim was undercount)"
- §3.2.4 "6 vault tools" → "12 vault tools (corrected per Track 6)"

### Track 10 (`10-existing-solutions-market-audit.md`)
- §1.2 License — updated to note commercial license obtained
- §1.2 Caveat — marked RESOLVED
- §11 Licensing audit row — updated to show license obtained +
  attribution requirements

No edits to Tracks 2, 3, 4, 6, 7, 8, 9 — they remain authoritative
for their domains; this doc supersedes their cross-cutting claims.

---

## 7. The one-page answer to "what do we do now"

After studying all 10 tracks holistically:

1. **Don't rewrite Tracks 1-10.** They remain the deep references
   for their topics. This Track 11 is the authoritative delta.

2. **Execute in phase order:** A → A' → B.0 → B.1 → B.2 → B.3 → C → D → E.

3. **Each phase is shippable independently.** Stop between phases
   for operator review + eval.

4. **Every change is feature-flagged** (`*_ENABLED`, `*_REVISION`,
   `*_BACKEND`). Default = current behaviour. Canary on admin
   accounts. Expand by tier.

5. **Use what's already paid-for first:**
   - LiteLLM native cost tracking, budgets, semantic cache,
     fallbacks, load balancing strategies.
   - SkillRegistry code (just needs files + wiring).
   - vault's 12 tools (routing rubric missing — Track 4 §4 drafts it).

6. **Adopt MIT/Apache tools (RouteLLM, Semantic Router, GPTCache,
   LangGraph patterns)** before writing custom. Build only what's
   uniquely ours (vault integration, Russian prompts, confidence
   estimator, TIER_MATRIX tie-in).

7. **Attribution required** if Arch-Router deployed:
   - "Built with DigitalOcean" in product UI (Settings → About,
     footer of Telegram bot `/help`, or docs site).
   - Retain full license in `LICENSES/` directory.
   - Model name in configs stays `kus-router` (internal alias);
     derivative-model-names-with-DigitalOcean-prefix rule applies
     only if we fine-tune.

8. **Next concrete session goal:** ship Phase B.0 (Arch-Router
   deployment + kus-router LiteLLM alias). ~3 hours. Zero risk if
   done with feature flag default-off.

---

## 8. What to read in what order (revised)

New reading order for operator:

1. **This Track 11 §3 and §7** — 2 pages, tells you the plan.
2. **Track 4 §4** — DRAFT prompts to approve.
3. **Track 6 §5** — P0/P1 agent list.
4. **Track 8 §3** — OpenRouter integration architecture.
5. **Track 9 §1** — 4-strategy routing.
6. **Track 10 §7-§9** — adopt vs build matrix.

Everything else is deep reference — read when working on that
specific topic.

---

## 9. Referenced commits (in project git history)

- `e59690b` Track 1 commit
- `77cb538` Track 2 commit
- `db19475` Track 3 commit
- `f732575` Track 4 commit
- `be47231` Track 0 README commit
- `db5b8d5` Track 5 commit
- `a3201fa` Track 6 commit
- `4123bde` Track 7 commit
- `deb142a` Track 8 commit
- `643506e` Track 9 commit
- `663aca6` Track 10 commit
- `f6783e5` last README update

Production commits (during same session):
- `e66e194` feat(telegram): live token streaming — Phase 11
- `3075cfd` fix(telegram): drop duplicate message.answer
- `54c5b71` feat(plans): migration 0014 user_plan enum extension
- `9b95671` fix(rate_limit): treat rpm/tpd <= 0 as unlimited
- `034eba8` docs(onboarding): correct gotcha #21

---

## 10. Final summary

**Nothing in Tracks 1-10 needs to be rewritten. Factual errors
corrected in-place (Tracks 1, 5, 10). Cross-cutting amendments
consolidated here. Revised plan: ship Phase B.0 (Arch-Router +
LiteLLM alias) as next concrete step; everything else follows the
now-unified roadmap in §3. No production touches required until
operator explicitly approves Phase B.0 start.**
