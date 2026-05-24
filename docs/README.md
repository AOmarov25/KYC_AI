# Индекс документации

Эта директория организована так, чтобы активные документы было легко найти, а исторические материалы не мешали работе.

## Актуальная документация

- `product/` — продуктовые требования, ТЗ и feature-спеки для пользователей.
- `architecture/` — архитектурные заметки, интеграции платформы и техническое направление.
- `billing/` — документы и шаблоны, связанные с оплатой.
- `security/` — RBAC, scopes и политики доступа.
- `ops/` — эксплуатационная документация, SLO, DR, chaos и runbook’и.

## Исторические / архивные материалы

- `archive/reviews/` — исторические code review и статусные снимки.
- `archive/closures/` — closure-документы и разовые implementation checkpoints.
- `archive/plans/` — устаревшие planning-документы, оставленные для traceability.

## С чего начать

- Продуктовый контур: `product/TZ-KuS-AI-Platform-v2.md`
- Ops-индекс: `ops/README.md`
- Политика доступа: `security/scope-policy.md`
- Шаблон биллинга: `billing/crypto-payments-usdt-template.md`
- **Полный каталог фаз: `onboarding/13-phase-history.md`** —
  обновлён 2026-04-25, включает routing/agent track (A, A',
  B.0…B.3, C.0; Stages 1.2 / 5 / 6) и feature track (Phases
  12–25 — cloud, microsandbox, research, memory, chats, projects,
  context, temp/isolated, sharing).

## Phase 5.x – 6.x (most recent)

- `dev/AUTO_DETECTION.md` — 4-layer agent decision flow (web search routing)
- `users/BOT_COMMANDS.md` — user-facing `/ask /search /code /think` reference
- `ops/eval-runbook.md` — Phase 6A daily eval pipeline on-call guide
- `ops/LLM_INTERNET_ACCESS.md` — shipped-state reference for web-search stack
- `ops/phase-5-3-rollout.md` — Phase 5.3 postmortem (SearXNG + agent loop)
- `ops/phase-5-4-TICKET.md` · `ops/phase-5-5-TICKET.md` — ticket history
- `ops/phase-6A-TICKET.md` · `ops/phase-6B-TICKET.md` · `ops/phase-6C-TICKET.md`
- `ops/ci-hygiene-post-mortem.md` — mandatory closure-report format
- `ops/runbook-sweep-TICKET.md` · `ops/dormant-modules-TICKET.md` — INT-2 deferrals
- `changelog/REFACTOR-2026-04.md` — consolidated April 2026 refactor log

## Phase 7 (model migration, April 2026)

- `ops/phase-7-full-production-brief.md` — original Phase 7 plan
- `ops/phase-7B-revised-brief-v2.md` — Session-A/B Option-A brief (authoritative)
- `../logs/phase-7A-complete.md` — Phase 7A closure (fetch cascade: Crawl4AI + ReaderLM-v2)
- `../logs/phase-7B-session-A-complete.md` — Session A closure (downloads + deploys)
- `../logs/phase-7B-complete.md` — Phase 7B full closure (LiteLLM switch + eval + decom)
- `../logs/phase-7B-eval-results.md` — post-migration eval (+6.06 pp vs baseline)
- `ops/phase-7C-autonomous-brief.md` — Phase 7C brief (auto-routing with bge-m3-zeroshot)
- `ops/routing-troubleshooting.md` — auto-routing ops runbook (tier matrix, overrides, debug)
- `../logs/phase-7C-complete.md` — Phase 7C closure (auto-routing with tier enforcement)

### Auto-routing at a glance

Phase 7C puts a classifier in front of every completion so users never pick
a model. Hook: `kycai.routing.auto_router_hook.AutoRouterHook`.

1. **Level 1** — explicit `/code` / `/think` → forced category (hint only).
2. **Level 2** — `bge-m3-zeroshot` POST `http://10.200.0.2:8085/route` returns
   one of `chat | reasoning | code` with a confidence score; falls back to
   the tier default on low confidence or service failure.
3. **Level 3** — `TIER_MATRIX` enforcement with descending-priority downgrade
   chain (`code → reasoning → chat`). Unknown tiers collapse to `free`.

Tier map:

| Tier       | Allowed categories                         | Default    | RPD   |
|------------|--------------------------------------------|------------|-------|
| `free`     | chat                                       | chat       |    10 |
| `chat_30`  | chat, reasoning                            | chat       |   100 |
| `chat_50`  | chat, reasoning, code                      | chat       |   500 |
| `api_100`  | chat, reasoning, code, embedding (override)| reasoning  | 3 000 |

See `ops/routing-troubleshooting.md` for log queries, override patterns
(`X-Auto-Route: false` for `api_100`), and how to extend the classifier.
