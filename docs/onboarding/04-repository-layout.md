# 04 — Repository Layout

> **Last updated:** 2026-04-23 · **Applies to:** `c3d0042`+

## Top level

```
/opt/kyc/  (= /data/projects/kyc, symlink alias)
├── docker-compose.yml                ← canonical compose (24 services)
├── docker-compose.models.v2.yml      ← LLM overlay (vllm-reasoning/coder, litellm overrides)
├── backend.Dockerfile                ← api-v1 / bot / cron image
├── litellm-config.yaml               ← LIVE mount → litellm-proxy
├── pyproject.toml                    ← uv / pip deps
├── Makefile                          ← test-all / test-live / smoke / eval
├── CLAUDE.md                         ← LLM-operator instructions (hard NOs, canonical paths, etc.)
├── README.md                         ← user-facing overview
├── .env.example                      ← env schema (committed)
├── .env                              ← runtime config (gitignored)
├── alembic.ini                       ← (relative; actual ini at src/kycai/db/alembic/alembic.ini)
├── src/                              ← Python source
│   ├── kycai/                      ← main package (see below)
│   └── shared/                       ← tiny shared utilities
├── tests/                            ← pytest tree (unit/, integration/, fake_redis.py, conftest.py)
├── scripts/                          ← ops tooling + one-shots
│   ├── pre_rebuild_snapshot.sh       ← snapshot + alembic sanity gate before compose recreates
│   ├── alembic_sanity.sh             ← gate against silent-truncate on create_table
│   ├── restore_postgres.sh           ← DR restore
│   ├── smoke-tests/                  ← api-v1-smoke.sh, external-api-check.sh
│   └── dr/                           ← multi-step DR scenarios
├── prometheus/
│   ├── prometheus.yml                ← scrape config
│   └── rules/                        ← alert rules per phase (phase_11_api.yml, phase_12_commerce.yml, …)
├── grafana/
│   ├── dashboards/                   ← provisioned JSON (phase-12-commerce.json, …)
│   └── provisioning/                 ← datasource + dashboard providers
├── traefik/
│   └── dynamic/                      ← file-provider config + README
├── monitoring/
│   └── metrics-exporter/             ← custom exporter helper
├── docs/                             ← product + ops + architecture + onboarding
│   ├── onboarding/                   ← this tree (Phase 13)
│   ├── dr/
│   │   ├── emergency-contacts.md     ← bus-factor template (Phase 11.5.2)
│   │   ├── decommission-log.md       ← record of removed services (Phase 11.6)
│   │   └── runbooks/                 ← api-v1-deployment.md, tunnel-infrastructure.md, db-*.md, …
│   ├── api/                          ← public API getting-started docs
│   ├── architecture/                 ← design docs (event-driven, remote-70B, OpenWebUI, …)
│   ├── ops/                          ← phase briefs + prerequisites
│   ├── product/                      ← product-side docs
│   ├── security/                     ← security considerations
│   ├── dev/                          ← developer guides
│   └── users/                        ← end-user docs (RU-first)
├── data/                             ← volumes + tmp workspaces
└── logs/                             ← phase-*-complete.md, pre-departure-state.md, backups/, metrics/
```

## `src/kycai/` — main package

```
src/kycai/
├── main.py                           ← FastAPI factory + lifespan
├── config/
│   ├── settings.py                   ← pydantic-settings Settings class (env-loaded)
│   └── plans.py                      ← PLANS dict + get_vault_limit() helpers
├── db/
│   ├── base.py                       ← SA Base declarative
│   ├── models.py                     ← ALL ORM classes (Phase 11 convention: one file)
│   ├── queries.py                    ← get_user_plan + small scalar helpers
│   ├── session.py                    ← engine / session factory / init_db
│   ├── redis.py                      ← redis pool init + health
│   └── alembic/
│       ├── alembic.ini
│       ├── env.py
│       └── versions/                 ← 0001_init_schema.py … 0013_subscription_events.py
├── api/                              ← FastAPI routers
│   ├── api_keys.py                   ← ck_live_ format + hash/verify primitives
│   ├── auth.py                       ← require_api_auth + authorize (JWT + API key)
│   ├── billing.py                    ← /api/billing/invoices + /api/billing/webhooks/usdt
│   ├── referrals.py                  ← /api/referrals/* (internal)
│   └── v1/                           ← /api/v1/* (Phase 11 — frozen contract)
│       ├── me.py                     ← /api/v1/me + api-keys CRUD
│       ├── notes.py                  ← notes CRUD + search
│       ├── folders.py
│       ├── revisions.py
│       └── docs_ui.py                ← swagger / redoc
├── telegram/                         ← aiogram handlers
│   ├── bot.py                        ← create_bot + create_dispatcher + router wiring
│   ├── main.py / handlers.py         ← entrypoints
│   ├── commerce_commands.py          ← Phase 12: /subscribe /plan /api_key /usage /billing_history
│   ├── subscription.py               ← Phase-prior: /upgrade /pay_pro /pay_zeroclaw (Stars)
│   ├── note_commands.py              ← /note new|list|open|edit|delete|rename|tags|search
│   ├── conflict_commands.py          ← note-merge conflict UI
│   ├── ai_commands.py                ← /ask /code /think
│   ├── admin_commands.py             ← /admin
│   ├── session_commands.py           ← /new /clear /history
│   ├── onboarding.py                 ← /start onboarding flow
│   ├── feedback.py                   ← /feedback
│   ├── referral_commands.py          ← /invite /redeem
│   ├── zeroclaw_commands.py          ← ZeroClaw-tier surface
│   ├── media_commands.py             ← photo / voice / document
│   ├── info_commands.py              ← /status /plan-info /help
│   ├── file_processing.py            ← OCR + extraction
│   └── middleware/                   ← Access + RateLimit + Observability
├── vault/                            ← Obsidian-style notes layer
│   ├── repository.py                 ← VaultRepository (CRUD + revisions + links)
│   ├── indexer.py                    ← embedding pipeline
│   ├── chunker.py                    ← tiktoken-based chunking (see gotchas)
│   ├── search.py                     ← hybrid_search (semantic + BM25 + RRF)
│   ├── agent_context.py              ← VaultAgentContext for tool-using LLM
│   └── …
├── billing/                          ← commerce domain
│   ├── service.py                    ← BillingService (create_invoice, confirm_payment)
│   ├── tier_upgrade.py               ← Phase 12: upgrade_user_tier + handle_invoice_paid
│   ├── notifications.py              ← Phase 12: notify_plan_upgraded
│   ├── webhook.py                    ← HMAC verifier + timestamp-window guard
│   └── models.py                     ← domain DTOs
├── rate_limit/                       ← per-tier limiters
│   └── limiter.py                    ← chat + vault_api limiters + burst guard
├── auth/                             ← JWT + API-key verify
├── profile/                          ← user domain
│   └── service.py                    ← get_or_create_user + find_user_id_by_telegram
├── referrals/                        ← Phase 5C
├── crypto/                           ← Fernet-based token encryption
├── agents/                           ← tool-using LLM agent loop
├── llm/                              ← LLMClient + sampling profiles (chat / reasoning / coder)
├── observability/                    ← Prometheus metrics + logging setup
│   ├── metrics.py                    ← Counter / Gauge / Histogram definitions + inc_ helpers
│   └── api_v1_metrics.py             ← API v1-specific counters
├── security/                         ← guardrails, audit log
├── tenancy/                          ← LiteLLM virtual-key provisioning
├── background/                       ← APScheduler registration (if present) + job bodies
├── ingest/                           ← crawl4ai, readerlm clients
├── search/                           ← web_search primitives
├── tools/                            ← LLM-callable tool executor
└── zeroclaw/                         ← dedicated container / user surface
```

## `tests/` — pytest tree

```
tests/
├── conftest.py                       ← shared fixtures (mocked PG/Redis/LLM/Docker)
├── fake_redis.py                     ← in-memory redis stub
├── unit/                             ← tests/unit/test_*.py (make test-all → this)
├── integration/                      ← live-infra tests (make test-live)
└── (a few legacy top-level tests/test_*.py — Phase 11 billing)
```

### Test naming conventions

- `test_<module>.py` for unit tests against that module.
- `test_<feature>_flow_integration.py` for end-to-end flow tests (see `test_commerce_flow_integration.py`).
- `@pytest.mark.live` for tests requiring real network / real LLM.
- `@pytest.mark.asyncio` for async test bodies.

## `scripts/` naming conventions

- `pre_rebuild_snapshot.sh <tag>` — pre-change backup gate + sanity check. Tag becomes part of the dump filename.
- `alembic_sanity.sh` — standalone sanity check for the migration head.
- `restore_postgres.sh <dump>` — DR restore.
- `dr/` — multi-step DR drill scripts.
- `smoke-tests/` — short "is the world OK" probes (`api-v1-smoke.sh`, `external-api-check.sh`).
- `phase_*_*.sh` — one-shot phase helpers (historical reference).

## Commit conventions

- Conventional commits: `feat(scope): …`, `fix(scope): …`, `refactor(scope): …`, `docs(scope): …`, `test(scope): …`, `ops(scope): …`, `security(scope): …`.
- Scope examples: `db`, `models`, `billing`, `telegram`, `obs`, `dr`, `compose`, `config`.
- Commit messages describe the **what** and **why**, list SHAs of touched files implicitly via diff, include verification output (tests passed count, health check status).
- Co-author trailer `Co-Authored-By: Claude Opus 4.7 …` stays for traceability.
- Phase closure reports at `logs/phase-<N>-complete.md` reference all SHAs + verification data.

## See also

- [05-data-model.md](05-data-model.md) — the ORM classes in `db/models.py` mapped to DB
- [06-request-flow.md](06-request-flow.md) — how a request traverses the packages above
- [08-development-workflow.md](08-development-workflow.md) — adding a new endpoint/command/migration
