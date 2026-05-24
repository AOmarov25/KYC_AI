# Refactor proposals — INT-1

Ranked by (risk × value). Auto-apply column: `YES` items land in INT-1
as separate `chore(...)` commits. MEDIUM/HIGH items are flagged for
user approval in INT-2.

| # | Issue | Risk | Value | Touches | Breaking | Auto? |
|---|---|---|---|---|---|---|
| 1 | Test-value drift post-f7c9e48 (fixed preflight) | LOW | HIGH | 1 file | N | ✅ DONE (67c1250) |
| 2 | `.env.example` missing 6 Phase 5.3+ keys | LOW | HIGH | 1 file | N | YES |
| 3 | AUTO_DETECTION.md omits weather_fetch / LIST-MODE / Trafilatura / pushgateway | LOW | MEDIUM | 1 file | N | YES |
| 4 | BOT_COMMANDS.md omits Phase 5.5 additions | LOW | MEDIUM | 1 file | N | YES |
| 5 | `redis:7-alpine` port 6379 bound to 0.0.0.0 | LOW | MEDIUM | compose | N | **NO — ops change** |
| 6 | Orphan candidate `events/`, `mcp/`, `multimodal/`, `temporal/` | LOW | LOW | 4 dirs | N | **NO — intentional scaffolding** |
| 7 | Dep upper bounds absent on aiogram/pydantic/httpx/sqlalchemy | MEDIUM | HIGH | 1 file | maybe | **NO — requires validation** |
| 8 | `api-blue` / `api-green` unhealthy (pre-existing) | MEDIUM | MEDIUM | healthcheck | Y | **NO — separate ops task** |
| 9 | Zero test coverage on streaming/voice/sandbox/zeroclaw | HIGH | MEDIUM | many files | N | **NO — Phase 7 sweep** |
| 10 | BOT_COMMANDS.md references Russian rate limits that no longer apply after f7c9e48 bump | LOW | LOW | 1 file | N | YES (combine with #4) |
| 11 | Phase 1-4 runbooks (20+ docs from 70a95b3 baseline) likely stale but unprobed | MEDIUM | LOW | many docs | N | **NO — needs per-runbook review** |
| 12 | `ci/check_traefik_security.py` — no recent use, CI presumably orphan | LOW | LOW | 1 file | N | **NO — unverified** |
| 13 | `tools/sandbox.py` + `tools/voice.py` 0% coverage, 0 callers | LOW | LOW | 2 files | N | **NO — same as orphan candidates** |
| 14 | `docker-compose.yml` `version:` key obsolete (warning on every compose run) | LOW | LOW | 1 file | N | YES |

## INT-1 auto-apply summary

Items 2, 3, 4 + 10 (combined), 14 — 4 separate `chore()` commits.

## MEDIUM/HIGH for user approval in INT-2

1. **Item 5 — redis bind-0.0.0.0**: security-motivated, requires
   restart, may break external dev tools. Proposal:
   `ports: - "127.0.0.1:6379:6379"` or drop public port entirely.
2. **Item 7 — dep upper bounds**: add `<4`, `<3`, `<1` on major libs.
   Run full suite after to verify no resolution changes.
3. **Item 6 — orphan scaffolding**: decision point. If Phase 7+ plans
   don't include Kafka/MCP/voice/Temporal, remove (~170 LOC total).
   If they do, leave as-is with a one-line placeholder comment each.
4. **Item 11 — Phase 1-4 runbook sweep**: one-hour manual review pass;
   mark stale, move to `docs/_archive/`, or delete.
5. **Item 9 — coverage sweep**: dedicated phase. Not in 6B/6C scope.

## HIGH items

None in this audit require HIGH-risk refactors. Everything flagged is
either LOW (docs / env) or MEDIUM (ops config / deps).
