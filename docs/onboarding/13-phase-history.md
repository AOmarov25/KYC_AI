# 13 — Phase History

> **Last updated:** 2026-04-25 · **Applies to:** `a76a15a`+

Condensed mini-changelog of everything shipped, phase by phase. Each
phase has a `logs/phase-<N>-complete.md` closure report with full
SHAs + verification data. This doc is the index.

> **Numbering note.** The repo accumulated two parallel "phase" tracks.
> The original *operational* track ran Phase 1 → Phase 13 (this doc
> originally stopped here). After Phase 13 (onboarding docs) two new
> overlapping tracks started:
>
> - **Routing/agent track** uses alphabetic phases — Phase A, A',
>   B.0…B.3, C.0 — and rollout *Stages* 1.2 / 5 / 6.
> - **Feature track** restarted numeric phases at Phase 12 — and
>   reuses some numbers already used by the operational track (e.g.
>   Phase 12 = *Bot Commerce* operationally **and** *Nextcloud
>   storage* in the feature migration docstrings; same for Phase 13).
>
> Where a number is reused, this doc keeps the older entry under its
> original heading and lists the newer one under a `Feature track —
> Phase NN` heading.

## Pre-history (Phases 1–6)

- **Phase 1** — Telegram bot skeleton, core aiogram handlers,
  `/start` onboarding, initial `users` + `admin_audit_log` schemas.
- **Phase 2** — auth + billing schema expansion
  (`billing_plans/invoices/transactions/subscriptions`,
  `user_profiles`, `user_settings`).
- **Phase 3** — `billing_transactions.from_address` + uniqueness.
  Phase 3 compose collapse to 4-file baseline.
- **Phase 4** — referrals (`user_referral_codes`, `referrals`), later
  `referral_rewards`.
- **Phase 5** — web search + crawl4ai + readerlm integration;
  LiteLLM virtual keys per user via Vault.
- **Phase 5.3** — web_search provider fan-out with observability.
- **Phase 5.5** — Phase-prior smoke-test discipline, external ground-
  truth pattern.
- **Phase 5C** — referrals GA-adjacent, `qualify_for_referee` hooked
  into payment webhook.
- **Phase 6A** — 40-query eval harness. Phase 6A dashboard.
- **Phase 6B.0** — smoke flakiness closed; agent_loop modes fixed.
- **Phase 6B** — memory / session work.

## Phase 7 — Routing + Models

- **7A** — LiteLLM complexity router with 5 signals (code, reasoning,
  tech, tokens, simple).
- **7B Session A** — coder/light/embed model swap on new endpoints;
  heavy untouched.
- **7B Session B** — LiteLLM aliases switched; eval +6.06pp.
- **7C** — auto-routing with AutoRouterHook + tier enforcement;
  `bge-m3-zeroshot` router.
- **Session B** — Tailscale-only monitoring + Phase 7 alerts.
- **Session C** — document/photo/voice handlers merged from
  external prototype.
- **Session D** — Grafana UID hygiene, 6 provisioned dashboards, 48
  panels, admin password rotated to `kycsessiond` (still pending
  final rotation).

## Phase 8 — Obsidian Vault

- **8A** — `user_notes` + 9 `/note` commands; 437→545 tests.
- **8B** — Hybrid RAG: `note_chunks` + HNSW + BM25 + RRF; 590/3
  tests; search P95=41ms.
- **8C** — conflict-resolution UI, revision gating.

## Phase 9 — Operations Hardening

- **9A** — retention cleanup cron.
- **9C** — silent-truncate incident (populated tables lost in
  migration `create_table` with existing data). Runbook written
  (`silent-truncate-alembic.md`).
- **9D** — alembic_sanity.sh gate, pre_rebuild_snapshot.sh, monthly
  DR drill cron, 6 DR runbooks. 736→799 tests.
- **9 closure** — bot redeployed via new safety flow.

## Phase 10 — Obsidian Depth

- **10A** — folders (migration 0009_user_notes_folder); 799→839 tests.
- **10B** — wikilinks (migration 0010_note_links).
- **10C** — revision history (migration 0011_note_revisions) with
  tier-capped rollback; 882→908 tests.
- **10 closure** — 34 commits total; 4 new LLM tools; Grafana + 2
  alerts live; 799→918 tests.

## Phase 11 — Public API

- **11A** — migration 0012_user_api_keys, `ck_live_` format, SHA-256
  hashing, scope taxonomy, rate_limit/vault_api counters + burst
  guard, JWT auth path.
- **11B** — `/api/v1/me`, `/notes`, `/folders`, `/revisions`, `/links`,
  `/search`, docs UI. 918→1086 tests.
- **11 closure** — 17 commits, API/v1 REST live + SDK + docs.

## Phase 11.5 — Deployment

- Deployed api-v1 container, Traefik v2.11 bump for Docker 29.1.3
  compat. Cloudflare Tunnel fronting `api.kycai.net`.
- Extensive tunnel-identity correction chain: three amendments over
  the closure report as we discovered the active tunnel is on an
  operator-managed host (NOT Alex1, NOT VPS 45.12.255.56 as earlier
  assumed), serving tunnel UUID `efdcead6-…`.
- External verification at 23:46Z via operator's mobile screenshot.
- Blue/green stopped (Phase 11.5 Track 2, pre-decommission).
- `ApiV1HealthProbeFailing` + `ApiV1HealthReadyFailing` alerts live;
  `ApiV1ContainerMissing` had the cadvisor label bug (fixed in 11.6).
- 13 commits total; bus-factor of `api.kycai.net` = 1 at close.

## Phase 11.5.2 — Bus-factor templates

- `docs/dr/runbooks/tunnel-infrastructure.md` — fill-in runbook for
  the operator-managed tunnel (host, UUID, CF account, ZT network,
  DNS, emergency procedures, rollback).
- `docs/dr/emergency-contacts.md` — operator + secondary + provider
  contacts template.
- `scripts/smoke-tests/external-api-check.sh` — portable 5-check
  probe runnable from phone / non-Mihomo client.
- `docs/dr/runbooks/external-diagnostics.md` — four methods to
  probe from outside Mihomo.
- 5 commits. Operator homework: fill the `_____` fields before
  departure for bus-factor ≥ 2.

## Phase 11.6 — Architectural Cleanup

- Commit 1 — removed spurious `ApiV1ContainerMissing` alert
  (cadvisor label mismatch on Alex1) + silently-broken
  `ApiV1RestartLoop` + `ApiV1HighMemory` (same issue).
- Commit 2 — pre-decommission snapshot + `docs/dr/decommission-log.md`.
- Commit 3 — removed api-blue / api-green from docker-compose.yml,
  Traefik file-provider config, prometheus scrape, blackbox probes.
  Containers `docker compose rm`'d.
- Commit 4 — consolidated `_resolve_user_id` duplicates into
  `find_user_id_by_telegram` (lookup-only) + `get_or_create_user`
  (create-on-absent) pair.
- Commit 5 — rewrote `docs/dr/runbooks/api-v1-deployment.md` for
  post-11.6 topology; new §5 "Deploying api-v1 updates" with 30-60s
  downtime procedure.
- Commit 6 — `TELEGRAM_WEBHOOK_URL` brand fix (kusai.net → kycai.net
  on .env; schema guidance in .env.example).
- Commit 7 — closure report.
- 7 commits; 1086 tests stable throughout.

## Phase 12 — Bot Commerce

- Commit 1 — migration 0013_subscription_events + `billing_plans`
  seed (free, pro). Scope adaptation (Option A): brief proposed new
  `invoices` table that would have shadowed Phase 11's
  `billing_invoices`; we only added `subscription_events`.
- Commit 2 — SubscriptionEvent ORM in `db/models.py`.
- Commit 3 — `kycai.billing.tier_upgrade` with
  `upgrade_user_tier` + `handle_invoice_paid`; wired into
  `BillingService.confirm_payment`.
- Commit 4 — `notify_plan_upgraded` Telegram DM (best-effort).
- Commit 5 — `/subscribe` + `/buy` commerce router
  (`commerce_commands.py`).
- Commit 6 — `/plan` command (plan label + rate-limit usage).
- Commit 7 — `/api_key list|new|revoke` with security-preserving
  full-key-shown-once semantics.
- Commit 8 — `/usage` + `/billing_history`.
- Commit 9 — commerce flow integration tests (mock-driven E2E).
- Commit 10 — 7 Prometheus metrics + 3 alert rules + 7-panel Grafana
  dashboard.
- Commit 11 — closure report.
- 11 commits; 1086 → 1127 tests.

## Phase 13 — Onboarding docs (this batch)

- Commit 12 — README + `01-project-overview` + `02-architecture`.
- Commit 13 — `03-stack-and-dependencies` + `04-repository-layout`
  + `05-data-model`.
- Commit 14 — `06-request-flow` + `07-business-logic`.
- Commit 15 — `08-development-workflow` + `09-operations`.
- Commit 16 — `10-dr-and-incidents` + `11-security-model` +
  `12-known-gotchas`.
- Commit 17 — this file + `14-glossary` + diagrams + closure.

## Routing & Agent Track (post-13, alphabetic + Stages)

These phases land on the routing / prompts / agent surface and run
in parallel with the feature track below. They were merged onto
`master` between 2026-04-24 and 2026-04-25.

### Phase A — `prompts_v2`

- New `prompts_v2` module gated by env flag `PROMPT_REVISION`
  (commit `7623152`).
- Tighter reasoning/chat sampling defaults per Track 4 §8
  (`d4cb98c`).
- Shadow-eval report + smoke runner (`ff05c40`).
- **Stage 1 gate failed** later — `prompts_v2` was *not* promoted
  out of shadow (`aadfe7d`, `45c29e6`); see Stage 1.2 below.

### Phase A' — Skills activation

- `SkillRegistry` activated; 5 initial skill files shipped
  (`75b8bb3`).
- Phase A' completion report at `logs/phase-a-prime-complete.md`.

### Phase B.0 — Arch-Router-1.5B

- Deploy `katanemo/Arch-Router-1.5B` as `kus-router` service
  (`a3ab984`).
- Initial KV-cache OOM at spec VRAM → Option B at 0.08 VRAM
  succeeded (`bd84c50`, `96b19c3`).
- LiteLLM `kus-router` model alias added (`b9409e5`).

### Phase B.1 — LiteLLM cache + latency routing

- Redis cache + latency-based routing enabled in LiteLLM
  (`75f0af0`).
- `DISABLE_SCHEMA_UPDATE` env + Phase B.1 incident report
  (`ab3a995`); LiteLLM image pinned to digest (`d0d81af`).

### Phase B.2 — Rule fast-path + arch-router hybrid

- Two-stage routing chain: rule fast-path before Arch-Router model
  call; ~200× speedup on the rule-hit path (`1545163`,
  `8e4ac87`).

### Phase B.3 — OpenRouter integration (canary-gated)

- OpenRouter cloud egress wired through LiteLLM (`f6766c4`).
- Migration `0015_cloud_budget_and_log` adds `cloud_budgets` +
  `cloud_call_log`.
- Plumbing shipped, canary idle at close (`8e4ea72`).

### Phase C.0 — Sub-agent framework

- Sub-agent framework foundation (`3798494`).
- Migration `0016_subagent_runs` (one row per sub-agent execution).
- `planner` specialist (`57e6495`).
- `spawn_subagent` tool integration in `agent_loop` (`4681ff6`).
- Settings/env plumbing for Stage 6 sub-agent activation
  (`f91b017`).
- 26 unit tests for framework + planner + agent_loop gating
  (`22b40c4`); planner quality eval harness (100 % pass after 3
  iterations) (`2d9635f`).
- Closure: `logs/phase-c0-complete.md` (`cf2b76f`, amended
  `22c5243`).

### Stage 1.2 — Multilingual mirroring (gate failed)

- Removed RU-primary bias from prompts_v2 (`27714bf`).
- Added a multilingual regression bullet to Stage 1.2 criteria
  (`63c1094`).
- Full 33-case eval — gate failed; `prompts_v2` not promoted
  (`aadfe7d`); re-eval after verbatim-numeric fix closed 2 of 3
  r1 regressions (`45c29e6`).
- Verbatim-numeric rule added to Evidence section (`d99a266`).

### Stage 5 — Cloud routing real activation

- Pre-call cloud budget gate (`1c09643`) and post-call cost-tracking
  writer (`55c9657`) — Stage 5.0 prereqs.
- LiteLLM image extended with sqlalchemy + asyncpg + structlog +
  pgvector (`3fa3756`).
- Bridged `TIER_MATRIX` (rate-limit) and `TIER_CLOUD_MATRIX`
  (plan) naming (`a61f1b1`); `or-deepseek-r1` alias added
  (`1b24deb`).
- LiteLLM `spec_from_file_location` re-entrancy trap fixed
  (`57f38ef`); async URL coercion + Prisma query-param strip +
  admin enum (`4122e17`); four Python-2-era tuple-except syntax
  bugs cleared (`9ce5706`).
- Variant-A truth-up — phantom rows deleted, docs corrected
  (`b1b9738`).
- Real OpenRouter activation: egress + fallback fixes
  (`35d429b`).
- Unified cloud cost tracking via LiteLLM proxy success_callback
  (`130015a`).
- Hybrid `bge-m3-escalate` backend live for both admins, threshold
  0.7 (`addc418`); investigation findings in `12a7a77`.
- Migration `0017_access_codes` committed retroactively
  (`909e2a3`).
- Audit reports: post-marathon verification 10 ❌ / 9 ⚠️ / 32 ✅
  (`eec6969`); tier-1 remediation (`ebc02c2`); vault test failures
  triaged as production-unaffected (`dc9c14c`); payment integration
  status — production-grade code, config gap only (`4681883`);
  backup verification surface format-mismatch soft-blocker
  (`56b8ac2`); SOFT-GO launch report (`0fd3346`).
- Pre-launch fixes (2026-04-25): backup script rewritten to use
  postgres-container `pg_dump v16` via docker-py (`be14e8c`);
  LiteLLM `background_health_checks=false` to stop OpenRouter
  probe storm (`a76a15a`).

### Stage 6 — Sub-agent activation (held)

- Sub-agent activation rollout was scoped via Phase C.0 settings
  plumbing (`f91b017`) but **disabled at marathon close**
  (`79e90d9`) pending separate review. Stage 6 flags are safe in
  production.

## Feature Track (post-13, restarted at Phase 12)

The feature track was numbered independently of the operational
track. Feature phase numbers come from the docstring at the top of
each Alembic migration in `src/kycai/db/alembic/versions/`.

### Feature track — Phase 12 — Nextcloud per-user storage

- Migration `0018_nextcloud_storage` adds Nextcloud columns on
  `users` (encrypted password + provisioning state).
- `src/kycai/cloud/{nextcloud,provisioning}.py` plus 5 `cloud_*`
  LLM tools and `/cloud` Telegram command.
- Tier-gated to enterprise / admin; per-user accounts provisioned
  via OCS, 2 GB quota, server-side encryption with per-user keys.

### Feature track — Phase 13 — Microsandbox VPS-lite

- Per-user isolated Docker container; 128 MB RAM, 0.01 CPU,
  64 PIDs, persistent `/workspace` (2 GB), `network=none`, 30 s
  exec, 5 min idle reap.
- Reuses the `kyc-sandbox` image and seccomp profile in
  `deployment/sandbox/{Dockerfile,seccomp.json,
  apparmor-kyc-sandbox,bootstrap_host.sh}`.
- 5 `micro_*` LLM tools + `/micro` command
  (`src/kycai/telegram/micro_commands.py`).
- Idle reaper job registered in `jobs/scheduler.py` at 60 s
  interval.

### Phase 14 — `/research` workflow

- Migration `0019_research_sessions` (audit + retention).
- FSM: `clarify` (≤ 10 turns) → editable plan with inline buttons
  → live progress executor (`web_search` + `fetch` per step) →
  format pick (docx / md / txt) → synth report.
- Redis 24 h scratch + Postgres `research_sessions` audit.
- Tier gate: pro+ (10 / month for pro, unlimited for ent / admin).

### Phase 15 — `/memory` user-editable blob

- Migration `0020_user_memory` adds `user_profiles.user_memory`
  (4000 char cap).
- Free-form prefs text appended to system prompt under a
  `USER PREFERENCES` header *below* core bot rules.
- `/memory` CRUD across all tiers; separate from vault and from
  `profile.notes`.

### Phase 16 — Multiple chats per user

- Migration `0021_user_chats` adds `user_chats` + `chat_messages`
  (1000 msgs / chat, FTS GIN index).
- `active_chat_id` pointer on `user_profiles`.
- Per-tier cap: free = 10, pro = 50, ent = 100, admin = ∞.
- `/chat` and `/chats` commands; switch shows the chat summary;
  auto-name after 4 messages.
- New `chat_recall` LLM tool searches the active chat plus 20
  neighbour chats.

### Phase 17 — Projects (folders for chats)

- Migration `0022_projects`.
- Per-tier cap: free = 3, pro = 20, ent = 50, admin = ∞.
- `active_project_id` scopes `/chats` listing, `chat_recall`, and
  new chat creation. Root mode = `project_id IS NULL`.
- `/project new | <n> | leave | rename | delete`. Soft-delete
  keeps chats as root chats.

### Phase 18 — Context prompt (per-chat / per-project)

- Migration `0023_context_prompts` adds two nullable text columns
  (4000 char cap each):
  - `user_chats.context_prompt`
  - `projects.context_prompt`
- Both inject into the agent loop **above** `/memory` and
  **below** `extra_system`. The project block applies to all
  chats inside it.
- `/context` shows both; `/context chat|project set|clear` edits.

### Phase 19 — Temporary chats

- Migration `0024_temp_chats` adds `user_chats.is_temporary`.
- Temp chats behave like regular chats but are excluded from
  `chat_recall` and reaped on a TTL.

### Phase 20 — Isolated chats

- Migration `0025_isolated_chats` adds `user_chats.is_isolated`.
- When `is_isolated = true`, the agent loop drops cross-chat
  recall, project context, and `/memory` — true single-chat mode.

### Phase 21 — Irreversible project delete

- `chats.projects.delete_project` — hard removes a project and
  *all* its chats (no soft-delete recovery).
- Code-only phase (no migration).

### Phase 22 — Project merging, chat moving, runtime type switching

- `chats.projects.merge_projects` — folds every chat from
  *source* into *target*, then deletes the source.
- `chats.repository.move_chat_to_project` — re-parents a chat
  across projects (or to root).
- `chats.repository.flip_chat_type` — toggle `is_temporary` /
  `is_isolated` flags on an existing chat at runtime.

### Phase 23 — Memory compression on overflow + import

- `profile.memory.compress_on_overflow` — when `/memory append`
  pushes content past the 4000-char cap, the smart compressor
  collapses older entries.
- `profile.memory_import` — pull a user's prior memory blob back
  into KycAI from another instance.

### Phase 24 — Telegram text-shape helpers

- `telegram.text_format` — presentation-layer helpers.
- `telegram.md_html` converts pipe-Markdown tables into
  fixed-width blocks (Telegram clients render them correctly
  inside `<pre>` only).
- `telegram.streaming` splits the accumulated buffer at logical
  boundaries (paragraph / sentence) instead of mid-text when the
  4096-char Telegram limit is reached.

### Phase 25 — Chat / project sharing

- Migration `0026_sharing` introduces three tables:
  `chat_invites`, `chat_members`, `project_members`.
- `chats.sharing` repo + `/chat invite | join | members | kick`
  and `/project invite | join | members | kick`.
- Multi-user broadcast wired into Telegram handlers.
- 13 / 13 unit tests pass; e2e green on the live database.

## Context

The marathon shape of the recent phases reflects intensive
development over a short window (2026-04-21 through 2026-04-25).
The operator's travel context drove a lot of "scaffold now, finish
later" decisions, particularly around:

- Payment secrets (scaffold complete, operator fills .env)
- Bus-factor templates (structure shipped, operator fills fields)
- Grafana password rotation (tracked, not rotated yet)
- HF_TOKEN rotation (tracked, not rotated yet)
- Landing page at `kycai.net` root (Phase 13+ scope)
- Stage 6 sub-agent activation (held; flags safe in production)

Each phase closure report documents the deferrals explicitly. None
are silent tech debt.

## See also

- Each phase's closure report at `logs/phase-<N>-complete.md`
- `logs/pre-departure-state.md` — operator's trip-start baseline
- Routing/agent track closures: `logs/phase-a-complete.md`,
  `logs/phase-a-prime-complete.md`, `logs/phase-b{0,1,2,3}-*.md`,
  `logs/phase-c0-complete.md`
- Stage 5 launch report: `logs/` (most recent
  `*launch-readiness*` / `*audit*` files dated 2026-04-25)
