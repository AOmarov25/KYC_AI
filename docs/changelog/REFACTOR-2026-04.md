# Post-Deployment Refactor — April 2026

## Summary

Merged **2026-04-20** via `--no-ff` merge commit `dce2e31` into `master`.
23 commits across 4 phases. **Zero production incidents.** All 6 LLM
containers remained healthy throughout; 3-prompt integration smoke test
passed before + after every phase.

## Stats

- **Files changed**: 53
- **Insertions**: +2,429
- **Deletions**: −1,205
- **Net delta**: +1,224 lines — growth driven by docs (runbooks +579, CLAUDE.md
  +198, tooling inventory +145) and tests (+357); pure refactor saved ~630
  lines of drift + dead code
- **Tests added**: 82 (65 unit + 17 integration)
- **Dashboards confirmed**: 2 custom (vLLM official, LiteLLM KyC)
- **Runbooks added**: 6 (4 incident + 2 maintenance)
- **Compose files collapsed**: 4 → 2

## Phase-by-phase

### Phase 2 — Quick wins (9 commits, +0/-~630)

| ID | Commit | Task |
|---|---|---|
| QW-1 | `7576054` | Remove duplicate `_ARCH_GUARDRAILS` in `bot_agent.py` |
| QW-2 | `7cc8b5d` | Remove obsolete `deployment/alex1/` standalone bundle |
| QW-3 | `c1dceba` | Remove orphan `kus-internal` Docker network |
| QW-4 | `1ce36eb` | Resolve LiteLLM config drift (`deployment/litellm/litellm-config.yaml` deleted) |
| QW-5 | `20ca39f` | Resolve sampling config drift (`deployment/config/` templates deleted) |
| QW-6 | `285b7ee` | Remove shadow `deployment/.env` + `.env.example` |
| QW-7 | `7160e27` | Rewrite `DEPLOY_GUIDE.md` for integration mode |
| QW-8 | `7a35eab` | Apply ruff format across `src/` + `tests/` (py314 PEP 758) |
| QW-9 | `1624ae5` | Verify alertmanager crash-loop fix persisted in baseline |

### Phase 3 — Consolidation (6 commits, compose 4 → 2 files)

| ID | Commit | Task |
|---|---|---|
| CN-1.1a | `14344f8` | Fold `main96.yml` override into root |
| CN-1.1b | `b7311b4` | Complete CN-1.1 — drop `vllm-8b` from `litellm-proxy.depends_on` |
| CN-1.2 | `2544696` | Remove `vllm.cuda.yml` (100 % dead-legacy overrides) |
| CN-1.3 | `5ae5852` | Remove dead `vllm-8b` + `vllm-24b` service defs |
| CN-1.4 | `84e8cac` | Add `COMPOSE_FILE` shortcut + purge stale `-f` flags in docs |
| CN-5 | `f4aacce` | README indexes for `scripts/` and `deployment/scripts/` |

CN-3 (rename `deployment/ → infrastructure/`) — **SKIPPED** (cost > value).
CN-2 and CN-4 — **already done in Phase 2** (QW-5 and QW-6), flagged to avoid duplicate work.

### Phase 4 — Enhancements (6 commits + 2 pre-merge cleanup)

| ID | Commit | Task |
|---|---|---|
| EN-1 | `821a649` | Rewrite `README.md` for integrated 3-model platform |
| EN-2 | `be38593` + `f1b54a2` | Consolidate `CLAUDE.md` at repo root + link fix |
| EN-3 | `c068551` | Test suite: `tests/unit/` (65) + `tests/integration/` (17) |
| EN-4 | `94f75d4` | 6 LLM-stack runbooks in `docs/ops/runbooks/` |
| EN-5 | (verify-only) | Grafana dashboards — 4 live, 22 panels total |
| EN-6 | `fafa86c` | Claude Code tooling inventory |

Pre-merge housekeeping (2 commits on branch):
- `dff78cc` — gitignore `.claude/` runtime state, untrack `scheduled_tasks.lock`
- `a7f4114` — commit Phase 1 `REFACTOR_AUDIT.md`

## What was NOT done (deferred)

Tracked in `REFACTOR_AUDIT.md` § future work. None block production.

- **Legacy `kus-ai-*` decommission** — 29 refs across `src/kycai/llm/provider.py`,
  `docker-compose.yml` env vars, tests, `deploy.sh`. Requires cutover of
  `api-blue` / `api-green` to new `kycai` alias first. Estimated 3-4 hours.
- **`deploy.sh` rewrite** — legacy `main96`/`70b`/`24b` topology orchestrator.
  Still functional for its original use case; low priority.
- **Orphan compose files** (`docker-compose.{70b,webhook,telegram.webhook,
  vllm.rocm}.yml`) — 0 doc refs, 0 runtime users. Safe to delete in a
  one-commit PR.
- **CI `ruff` gate** — already in `.github/workflows/ci.yml`, confirmed
  during EN-3; no new workflow needed.
- **9 pre-existing test failures** (`test_platform_scaffolds.py`,
  `test_telegram_webhook.py`, `test_ready_checks*.py`, etc.) — exist on
  `master` both before and after refactor. Not caused by refactor;
  separate technical debt.

## Rollback procedure

Either scope works — the whole merge is one atomic commit.

### Option A — revert just the merge (safest, keeps history)

```bash
cd /data/projects/kyc
git revert -m 1 dce2e31
docker compose up -d --force-recreate
# Verify: 3-prompt smoke, container healthchecks, pytest tests/unit/
```

### Option B — hard reset to pre-refactor baseline

Detailed procedure in [`/data/models/backups/pre-refactor-20260419/ROLLBACK.md`](../../../../../data/models/backups/pre-refactor-20260419/ROLLBACK.md).

```bash
git checkout master
git reset --hard pre-refactor-20260419
docker compose -f docker-compose.yml -f docker-compose.main96.yml \
  -f docker-compose.vllm.cuda.yml -f docker-compose.models.v2.yml \
  --env-file .env -p kyc up -d --force-recreate
# NB: baseline used the old 4-file invocation
```

Both options preserve the `kyc_hf_cache` Docker volume (model weights safe).

## Tags

- `pre-refactor-20260419` — baseline, before Phase 2
- `phase3-cn1-before`    — before compose consolidation
- `phase3-cn1-after`     — after compose consolidation
- `refactor-phase4-complete` — branch tip before merge (at `a7f4114`)

## Remote state

Local-only repo. `git remote -v` returns no entries. When remote is
configured in the future:
```bash
git remote add origin <url>
git push -u origin master --tags
```

## Next steps (candidates for Phase 5)

1. **Decommission `kus-ai-*` references** — most impactful cleanup (see REFACTOR_AUDIT §3.2)
2. **Alex2 HA** — currently a SPOF for chat tier. Runbook `maintenance-scale-out.md` Option B describes the pattern.
3. **Prefix cache hit-rate monitoring** — validate MTP-off decision is still the right call with production traffic.
4. **Remote git** — set up origin + push everything.
5. **Content filter / abliterated disclaimer** — see CLAUDE.md § Hard NOs (abliterated + no-filter has only a disclaimer requirement today).

---

*Generated from merge commit `dce2e31` at 2026-04-20. History preserved in `git log --first-parent master` for high-level view, `git log master` for drill-down.*
