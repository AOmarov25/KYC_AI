# Docs-vs-reality matrix — 2026-04-20

## Fresh (updated today during Phase 5.x-6.x)

| Doc | Last git | Subject | State |
|---|---|---|---|
| docs/ops/phase-6A-TICKET.md | e754827 | Phase 6A closeout | CURRENT |
| docs/ops/phase-6B-TICKET.md | e754827 | Phase 6B open | CURRENT |
| docs/ops/phase-6C-TICKET.md | e754827 | Phase 6C open | CURRENT |
| docs/ops/eval-runbook.md | e754827 | 6A eval operations | CURRENT |
| docs/ops/phase-5-5-TICKET.md | f7434f8 | 5.5 scope | CURRENT |
| docs/ops/phase-5-4-TICKET.md | f7434f8 | 5.4 reopen | CURRENT |
| docs/ops/phase-5-3-rollout.md | 4376251 | 5.3 postmortem | CURRENT |
| docs/ops/LLM_INTERNET_ACCESS.md | 4376251 | shipped-state ref | CURRENT |
| docs/ops/runbooks/phase-5-3-searxng-down.md | 4376251 | 5.3 runbook | CURRENT |
| docs/ops/runbooks/phase-5-3-auto-detection-broken.md | 4376251 | 5.3 runbook | CURRENT |

## Drifted (describe pre-Phase-5.5 state)

| Doc | Last git | Drift kind |
|---|---|---|
| docs/users/BOT_COMMANDS.md | 4376251 | **PARTIAL** — predates Phase 5.5; doesn't mention `weather_fetch`, Trafilatura fallback, search-URL filter, LIST-MODE rule, Mihomo proxy, rate-limit bump |
| docs/dev/AUTO_DETECTION.md | 4376251 | **PARTIAL** — describes 4-layer defense per Phase 5.3 only; no weather_fetch branch, no LIST-MODE, no Trafilatura fallback, no Phase 6A eval counters |

## Baseline (Phase 1-4 era, may be stale — not probed for Phase 5.x)

The following 20+ docs were last touched in commit `70a95b3`
("chore: pre-refactor baseline 2026-04-19T22:45:07+00:00") which was a
sweep. Real dates are older; content describes Phase 1-4 refactor.
Not probed for accuracy — out of INT-1 scope. Candidates for later
cleanup:

- docs/ops/slo.md, monitoring.md, disaster-recovery.md, chaos-e2e-matrix.md
- docs/ops/runbooks/runbook-{api-down,bot-lag,db-saturation,internal-endpoints-policy,rollout-run-card,vault-issues}.md
- docs/security/{scope-policy,rbac-scope-matrix}.md
- docs/product/TZ-{referral-system-v1,KuS-AI-Platform,KuS-AI-Platform-v2}.md
- deployment/docs/DEPLOY_GUIDE.md

## Presence-of-feature checks

| Feature shipped | Doc coverage |
|---|---|
| weather_fetch (Phase 5.5) | 2 files mention (tickets only — NOT in BOT_COMMANDS or AUTO_DETECTION) |
| Trafilatura fallback | 1 file (ticket) |
| LIST-MODE rule | 2 files (ticket + AUTO_DETECTION missing actual) |
| search-URL filter | 1 file |
| wttr.in | 2 files |
| ofelia / pushgateway | 2 / 1 files (runbooks) |

## Auto-apply updates (INT-1)

- `docs/dev/AUTO_DETECTION.md` — add weather_fetch branch, LIST-MODE rule,
  Trafilatura fallback, pushgateway, updated observability counters.
- `docs/users/BOT_COMMANDS.md` — add weather query capability, mention
  Mihomo proxy as transparent to user, update rate limits.
- `.env.example` — add Phase 5.3/5.4/5.5 env keys (excluding SEARXNG_SECRET).
