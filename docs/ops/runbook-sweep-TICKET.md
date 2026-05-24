# Ticket — Runbook Sweep Phase 1-4

**Status**: **Closed 2026-04-21** — resolved in INT-2B Pass B (commits
0da692e → ba43467). See `audit/docs-sweep-plan.md` for the executed
categorization (67 files: 24 keep, 10 update, 1 delete, 3 merge → 1,
2 security docs updated, 17 archive unchanged). Runbooks under
`docs/ops/runbooks/` were retained per the brief's substantive-content
guardrail (> 20 LOC threshold).

Original deferral context follows.

---

**Status (original)**: Deferred from INT-1. Low priority, high tedium.

## Scope

20+ older runbooks in `docs/ops/runbooks/` and other `docs/ops/*.md`
last touched in commit `70a95b3` (baseline snapshot, 2026-04-19).
Real content predates the pre-refactor baseline — reflects Phase 1-4
architecture (pre-Mihomo proxy, pre-SearXNG, pre-weather_fetch, pre-
Phase-6A eval).

## Not blocking

- Phase 6B (memory)
- Phase 6C (observability / cost)
- Phase 7 (scaffolding resolution)

User-facing docs (`docs/users/BOT_COMMANDS.md`) and dev architecture
(`docs/dev/AUTO_DETECTION.md`) are current as of INT-1 commit `7e3ca56`.

## Scope check before starting

```bash
find docs/ops -type f -name '*.md' -newer <phase-5-start-date>
```

List which docs are actually obsolete vs still correct. Avoid "rewrite
everything" trap — update only what reflects shipped code.

## Candidates to probe

- `docs/ops/slo.md` — likely SLO targets from pre-Phase-5 era
- `docs/ops/monitoring.md` — pre-Grafana-Phase-5.3 dashboards
- `docs/ops/disaster-recovery.md` — pre-Mihomo network picture
- `docs/ops/capacity-and-chaos-planning.md` — merged Pass B.5 (2026-04-21)
  from chaos-e2e-matrix.md + production-e2e-chaos.md + capacity-planning-template.md
- `docs/ops/runbooks/runbook-{api-down,bot-lag,db-saturation,internal-endpoints-policy,rollout-run-card,vault-issues}.md`
- `docs/security/*.md`
- `docs/product/TZ-*.md` — requirements docs; policy call whether to
  keep/move to `_archive`.

## Estimated effort

1 session of focused docs work, ~10-15 atomic `docs:` commits.
