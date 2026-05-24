# Ticket — Dormant Modules: Keep or Delete?

**Status**: **Partially resolved in INT-2B Pass C.2 (2026-04-21)**.
Evidence-based re-audit corrected the INT-1 ticket's original table:
several modules had been marked 0-caller but actually **are wired in**
(zeroclaw via main.py + telegram/zeroclaw_commands.py, workspace via
tests/test_workspace_security.py, streaming via two dedicated test
files). Updated findings below. Design decision on the truly-dormant
subset (`tools/sandbox.py` + `tools/voice.py`) still required from
owner.

## Updated findings (INT-2B Pass C.2 grep-based re-audit)

### Wired in — NOT dormant, leave alone

| Module | LOC | Wiring evidence |
|---|---|---|
| `src/kycai/zeroclaw/` | ~300 | imported from `main.py:263-264`, `telegram/zeroclaw_commands.py:14`; 10 dedicated test files under `tests/test_zeroclaw_*` |
| `src/kycai/workspace/manager.py` | 163 | covered by `tests/test_workspace_security.py` (safety-critical path-traversal tests) |
| `src/kycai/telegram/streaming.py` | 92 | covered by `tests/test_streaming_chunking.py` + `tests/test_typing_best_effort.py` + `tests/test_telegram_chaos_scenarios.py` |
| `src/kycai/telegram/subscription.py` | ~47 | 24% coverage, has `tests/test_api_subscriptions_*` |
| `src/kycai/telegram/referral_commands.py` | ~36 | 22% coverage, has `tests/test_api_referrals_*` |

These show 0% coverage in the **unit suite** (`tests/unit/`) only because
the tests for them live under top-level `tests/` (integration-adjacent
test files). Not dormant code.

### Truly dormant — 0 callers, 0 tests, docstring-marked in Pass C.2

| Module | LOC | Action |
|---|---|---|
| `src/kycai/tools/sandbox.py` | 86 | **deleted 2026-04-21** (INT-2B reserve commit) |
| `src/kycai/tools/voice.py` | 43 | **deleted 2026-04-21** (INT-2B reserve commit) |

Owner decision: **DELETE**. Rationale: neither sandbox nor voice is
on the Phase 6B (memory) or Phase 6C (observability) roadmap, and
unlike the Phase 7+ scaffolds (`events/`, `mcp/`, `multimodal/`,
`temporal/`) they had no documented target feature. Git history
preserves the code if revived. Removed from `src/kycai.egg-info/
SOURCES.txt` on next build.

### Phase 7+ scaffolds (INT-2 commit 4)

`events/`, `mcp/`, `multimodal/`, `temporal/` __init__.py files carry
TODO(phase-7) markers. Same policy applies.

### RAG module

`src/kycai/rag/*` — not probed in this pass; outside INT-2B scope.
Revisit in Phase 6B (memory) scope definition.

## Question

Are these intentional future features or abandoned experiments?

## Options

- **Keep** — add `TODO(phase-X)` markers like the Phase 7 scaffolds.
  Cost: ongoing cognitive overhead, but cheap.
- **Delete** — verify zero external refs with
  `grep -rn "from kycai.X"`, delete module + its stale tests in the
  same commit. Cost: loss of prior work if revived later, but
  `git log` preserves history.
- **Document dormant** — keep code but add deprecation warning on
  import, schedule deletion in N months if not revived.

## Decision input needed

From user: which modules (if any) are on the Phase 7+ roadmap?

## Blocking

Nothing. Pure cleanup ticket. Safe to leave open indefinitely.
