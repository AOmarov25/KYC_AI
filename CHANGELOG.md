# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [7.0.0] - 2026-04-21

Phase 7: Self-hosted infrastructure + uncensored models + auto-routing.
41 commits merged to `master` (`7ffc532`), 0 rollbacks, 426 tests passing.
Tagged `phase-7-merged` at merge SHA; individual phase tags
`phase-7a-complete`, `phase-7b-complete`, `phase-7c-complete`.

### Added (Phase 7C — Auto-routing)

- Auto-routing service `kyc-router-service` on Alex2:8085
  (`MoritzLaurer/bge-m3-zeroshot-v2.0` classifier, CPU-only, ~160 ms P95)
- `AutoRouterHook` LiteLLM pre-call hook for 3-level routing
  (explicit `/code` + `/think` → zero-shot classification → tier enforcement)
- Virtual-key tier metadata (`free`, `chat_30`, `chat_50`, `api_100`) with
  descending-priority downgrade chain `code → reasoning → chat`
- Admin-role bypass: master-key calls with an explicit `kus-*` alias
  skip the classifier (preserves eval harness behavior)
- `scripts/migrate_tier_metadata.py` — idempotent backfill of
  `metadata.tier` on existing LiteLLM virtual keys based on `max_budget`
- Grafana dashboard `phase-7c-routing` (12 panels, auto-provisioned)
- `docs/ops/routing-troubleshooting.md` operational runbook
- 27 new unit tests for tier enforcement + hook behavior

### Added (Phase 7B — Uncensored model stack)

- `huihui-ai/Huihui-Qwen3-Coder-30B-A3B-Instruct-abliterated` (BF16 on
  disk, vLLM FP8 on-load) on Alex1:8005 as `kus-coder`
- `huihui-ai Qwen3.5-9B abliterated Q5_K_M` on llama.cpp ROCm
  (Alex2:8080) as `kus-chat` (light tier)
- `Qwen3-Embedding-0.6B Q8_0` embedding service on llama.cpp ROCm
  (Alex2:8084) as `kus-embed`
- KV swap-to-RAM offload: `--swap-space 20` on heavy, 15 on coder
- Post-Phase-7B housekeeping: YAML prune of decommissioned services,
  HF_TOKEN rotation runbook, `RAG_EMBEDDER_DIMS=1024` alignment

### Added (Phase 7A — Self-hosted fetch cascade)

- `kyc-crawl4ai` Docker service on Alex2:11235
  (Playwright-based, handles Cloudflare and JS-heavy sites)
- `kyc-readerlm` ReaderLM-v2 service on Alex1:8083
  (HTML → Markdown, 131K context)
- Fetch cascade: Trafilatura → Crawl4AI → ReaderLM → Jina (emergency
  fallback, now optional rather than hard-dependency)

### Changed

- Phase 6A eval accuracy: 69.70% → 75.86% (+6.16 pp across Phase 7)
- LiteLLM aliases consolidated: `kus-reasoning` (heavy), `kus-coder`,
  `kus-chat` (light), `kus-embed`
- `RAG_EMBEDDER_DIMS`: 1536 → 1024 (matches Qwen3-Embedding-0.6B)
- Alex2 disk: 98 GB → 914 GB via online LVM extension
- Web fetch cost: Jina API subscription → $0 (fully self-hosted)
- `/start` + `/status` Telegram surfaces now explain auto-routing and
  display the tier's allowed categories

### Removed

- Censored `Qwen/Qwen3-Coder-30B-A3B-Instruct-FP8` container (replaced
  by abliterated BF16→FP8; volume preserved 7 days for rollback)
- Old Qwen3.6-35B Heretic light on Alex2 (replaced by Qwen3.5-9B;
  volume preserved 7 days)
- Stale YAML service definitions for decommissioned containers
- Jina API hard-dependency (now optional emergency fallback only)

### Security

- `LITELLM_MASTER_KEY` rotated (2026-04-21, automated)
- `HF_TOKEN` rotation runbook documented (human action pending)
- `.env.example` sanitized — 19 real credential literals replaced with
  `REPLACE_ME_*` placeholders. Full audit trail in
  `logs/SECURITY-ROTATION-2026-04-21.md`.

### Fixed

- Admin-role auto-routing regression discovered by first Phase 6A eval
  rerun (Phase 7C Commit 9 — explicit `kus-*` now respected)
- `acompletion` vs `completion` filter in LiteLLM `async_pre_call_hook`
  (the async chat path emits `acompletion`, caught mid-rollout)
- LiteLLM / Prometheus config reload bind-mount inode trap — always
  use `docker compose up -d --force-recreate <service>` rather than
  relying on `/config/reload` or SIGHUP

### Protocol

- `kyc-api-blue-1` / `kyc-api-green-1` preserved untouched (user's
  Ubuntu auto-update system, unhealthy baseline is pre-existing)
- Recovery anchor `recovery-point-before-phase-7` branch preserved immutable
- `master` never force-pushed, never pushed to remote during Phase 7

---

## [8.0.0] - 2026-04-21

Phase 8: Obsidian Vault — personal RAG-backed notes inside Telegram.
See `logs/phase-8{A,B,C}-complete.md` and the closure report
`logs/phase-8C-complete.md`.

### Added

- **Phase 8A** — `user_notes` schema + pgvector + 9 `/note <sub>`
  Telegram commands; 437 → 545 tests.
- **Phase 8B** — Hybrid RAG over notes: `note_chunks` + HNSW + BM25
  + RRF; per-user RAG context injection with `untrusted_notes`
  guardrail; search P95 = 41 ms; 545 → 590 tests.
- **Phase 8C** — Conflict-resolution UI (3-way merge, variant C);
  inline diff rendering for Telegram MarkdownV2; 8 `vault_*`
  function-calling tools (tier-ACL gated); RAG metrics + alert
  rules.

## [9.0.0] - 2026-04-22

Phase 9: Operations hardening — DR, backups, alembic safety, monthly
DR drill cron, six DR runbooks. See `logs/phase-9-complete.md`.

### Added

- **9A** — retention cleanup cron; integration tests for scheduler
  jobs.
- **9B** — backup automation (Postgres + named volumes), integration
  tests for shell scripts.
- **9C** — silent-truncate Alembic incident runbook.
- **9D** — `scripts/alembic_sanity.sh` gate, `pre_rebuild_snapshot.sh`,
  monthly DR drill, six DR runbooks. 736 → 799 tests.

## [10.0.0] - 2026-04-22

Phase 10: Obsidian Depth — folders, wikilinks, revision history.
See `logs/phase-10-complete.md`.

### Added

- **10A** — folders (migration `0009_user_notes_folder`); 799 → 839
  tests.
- **10B** — `[[wikilinks]]` (migration `0010_note_links`); backlinks
  + broken-link views.
- **10C** — revision history (migration `0011_note_revisions`) with
  tier-capped rollback; 882 → 908 tests.
- 4 new vault LLM tools; Grafana dashboard + 2 alerts
  (`BrokenLinksRatioHigh`, `RevisionsExplosion`); cross-feature
  integration tests.

## [11.0.0] - 2026-04-22

Phase 11: Public `/api/v1` REST surface + Python SDK.
See `logs/phase-11-complete.md`.

### Added

- Migration `0012_user_api_keys` (`ck_live_…` format, SHA-256 hash,
  scope taxonomy).
- Rate-limit + `vault_api` counters with burst guard; JWT auth path.
- `/api/v1/{me,notes,folders,revisions,links,search}`; docs UI.
- Python SDK + cross-user isolation tests; 918 → 1086 tests; API
  metrics + Grafana dashboard + alerts.

## [11.5.0] - 2026-04-22

Deployment of Phase 11 surface behind Cloudflare Tunnel.

### Added

- `api-v1` service in `docker-compose.yml`; Traefik v2.11 bump for
  Docker 29.1.3 compat.
- Five Phase 11.5 alert rules (one — `ApiV1ContainerMissing` — was
  fixed in 11.6 due to a cadvisor label mismatch).
- External smoke probe; runbook for api-v1 deployment + rollback.
- Cloudflare Tunnel fronting `api.kycai.net`; tunnel UUID
  `efdcead6-…` runs on an operator-managed host.

### Fixed

- Tunnel-topology docs corrected through three amendments after the
  active tunnel was found to live on a separate host (not Alex1, not
  the VPS).

## [11.5.2] - 2026-04-22

Bus-factor templates for the operator-managed tunnel.

### Added

- `docs/dr/runbooks/tunnel-infrastructure.md` (fill-in template).
- `docs/dr/emergency-contacts.md`.
- `scripts/smoke-tests/external-api-check.sh` — 5-check phone-runnable
  probe.
- `docs/dr/runbooks/external-diagnostics.md`.

## [11.6.0] - 2026-04-22

Architectural cleanup post-Phase-11.5.

### Removed

- Spurious `ApiV1ContainerMissing` / `ApiV1RestartLoop` /
  `ApiV1HighMemory` alerts (cadvisor label mismatch on Alex1).
- `api-blue` / `api-green` services (compose, Traefik file-provider,
  prometheus scrape, blackbox probes); containers `compose rm`'d
  after a pre-decommission snapshot.

### Changed

- Consolidated `_resolve_user_id` duplicates into
  `find_user_id_by_telegram` + `get_or_create_user`.
- `docs/dr/runbooks/api-v1-deployment.md` rewritten for post-11.6
  topology with new §5 (30-60 s downtime procedure).
- `TELEGRAM_WEBHOOK_URL` brand fix (`kusai.net → kycai.net`).

## [12.0.0] - 2026-04-22

Phase 12 (operational track): Bot Commerce.
See `logs/phase-12-complete.md`.

### Added

- Migration `0013_subscription_events` + `billing_plans` seed
  (free, pro).
- `kycai.billing.tier_upgrade.upgrade_user_tier` +
  `handle_invoice_paid`; wired into `BillingService.confirm_payment`.
- `notify_plan_upgraded` Telegram DM (best-effort).
- `/subscribe`, `/buy`, `/plan`, `/usage`, `/billing_history`,
  `/api_key list|new|revoke` (full key shown once).
- 7 Prometheus metrics + 3 alert rules + 7-panel Grafana dashboard.
- 11 commits; 1086 → 1127 tests.

## [13.0.0] - 2026-04-23

Phase 13 (operational track): Onboarding documentation.
See `logs/phase-13-docs-complete.md`.

### Added

- `docs/onboarding/01..14` (overview, architecture, stack,
  repository layout, data model, request flow, business logic,
  development workflow, operations, DR + incidents, security model,
  known gotchas, **phase history**, glossary).
- Onboarding diagrams.

## [Unreleased] - Routing/Agent + Feature Tracks (2026-04-23..2026-04-25)

Two parallel post-Phase-13 tracks. **Phase numbering note:** the
feature track restarts numeric phases at Phase 12, reusing some
numbers from the operational track; the docstring at the top of
each Alembic migration is the source of truth. See
`docs/onboarding/13-phase-history.md` for the full index.

### Added (Routing/Agent track)

- **Phase A** — `prompts_v2` module gated by `PROMPT_REVISION` env;
  shadow-eval + smoke runner. *Not promoted* — Stage 1 gate failed.
- **Phase A'** — `SkillRegistry` activated; 5 initial skill files.
- **Phase B.0** — `katanemo/Arch-Router-1.5B` deployed as
  `kus-router` (Option B, 0.08 VRAM).
- **Phase B.1** — Redis cache + latency-based LiteLLM routing;
  `DISABLE_SCHEMA_UPDATE` env; image pinned to digest.
- **Phase B.2** — Rule fast-path + Arch-Router hybrid chain; ~200×
  speedup on the rule-hit path.
- **Phase B.3** — OpenRouter cloud egress wired through LiteLLM;
  migration `0015_cloud_budget_and_log` (`cloud_budgets` +
  `cloud_call_log`).
- **Phase C.0** — Sub-agent framework + `planner` specialist;
  migration `0016_subagent_runs`; `spawn_subagent` tool integration;
  26 framework tests; 100 % planner-eval pass.
- **Stage 1.2** — Multilingual mirroring (RU-primary bias removed);
  `prompts_v2` re-evaluated, gate still failed; verbatim-numeric
  Evidence rule landed.
- **Stage 5** — Real OpenRouter activation: pre/post-call cloud
  budget gate + cost tracking; LiteLLM image extended (sqlalchemy +
  asyncpg + structlog + pgvector); `TIER_MATRIX` ↔
  `TIER_CLOUD_MATRIX` bridged; egress + fallback fixes; unified
  cost tracking via LiteLLM proxy success_callback; hybrid
  `bge-m3-escalate` backend live for both admins (threshold 0.7);
  migration `0017_access_codes` retroactively committed.
- **Stage 6** — Sub-agent activation **held**; flags safe in
  production.

### Added (Feature track — restarted numbering)

- **Phase 12 (feature)** — Nextcloud per-user storage; migration
  `0018_nextcloud_storage`; 5 `cloud_*` LLM tools + `/cloud`
  command; enterprise/admin tier; 2 GB / user, server-side
  encryption with per-user keys.
- **Phase 13 (feature)** — Per-user microsandbox VPS-lite; reuses
  `kyc-sandbox` image + seccomp profile; 5 `micro_*` LLM tools +
  `/micro` command; 60 s idle reaper job.
- **Phase 14** — `/research` multi-step workflow; migration
  `0019_research_sessions`; pro+ tier (10 / month for pro,
  unlimited for ent / admin); FSM clarify → editable plan → live
  exec → format pick → synth report.
- **Phase 15** — `/memory` user-editable preferences blob;
  migration `0020_user_memory` (`user_profiles.user_memory`,
  4000 char cap); injected under `USER PREFERENCES` header below
  bot rules.
- **Phase 16** — Multiple chats per user; migration
  `0021_user_chats` (`user_chats` + `chat_messages`,
  1000 msgs / chat, FTS GIN); `/chat`, `/chats`; per-tier cap
  (free 10 / pro 50 / ent 100 / admin ∞); `chat_recall` LLM tool.
- **Phase 17** — Projects (folders for chats); migration
  `0022_projects`; per-tier cap (free 3 / pro 20 / ent 50 /
  admin ∞); `/project new|<n>|leave|rename|delete`.
- **Phase 18** — Per-chat / per-project context prompts; migration
  `0023_context_prompts` (4000 char cap each); injected above
  `/memory` and below `extra_system`.
- **Phase 19** — Temporary chats; migration `0024_temp_chats`
  (`user_chats.is_temporary`); excluded from `chat_recall`,
  reaped on TTL.
- **Phase 20** — Isolated chats; migration `0025_isolated_chats`
  (`user_chats.is_isolated`); single-chat mode (no recall, no
  project context, no `/memory`).
- **Phase 21** — Irreversible project delete (hard remove of
  project + all its chats; no migration).
- **Phase 22** — Project merging, cross-project chat moving,
  runtime chat-type switching (no migration).
- **Phase 23** — Memory compression on overflow + cross-instance
  memory import.
- **Phase 24** — Telegram text-shape helpers — fixed-width tables,
  logical-boundary buffer splitting at the 4096-char limit.
- **Phase 25** — Chat / project sharing; migration
  `0026_sharing` (`chat_invites` + `chat_members` +
  `project_members`); `/chat invite|join|members|kick`,
  `/project invite|join|members|kick`; multi-user broadcast.

### Changed

- LiteLLM image now extended with `sqlalchemy + asyncpg + structlog
  + pgvector` (Stage 5 prereq for cost tracking).
- LiteLLM `background_health_checks` disabled (2026-04-25,
  `a76a15a`) to stop the OpenRouter probe storm.

### Fixed

- Backup script switched from host `pg_dump v17` to
  postgres-container `pg_dump v16` via docker-py, restoring
  v16-compatible hourly dumps (2026-04-25, `be14e8c`).
- LiteLLM `spec_from_file_location` re-entrancy trap; async URL
  coercion + Prisma query-param strip + admin enum; four
  Python-2-era tuple-except syntax bugs in HEAD.

### Deferred / Not yet shipped

- Stage 6 sub-agent activation (flags safe).
- HF_TOKEN rotation.
- Grafana password rotation.
- `_json_chat()` `max_tokens` latent issue (no recent git history;
  doc at `/tmp/_json_chat-deferred.md`).

---
