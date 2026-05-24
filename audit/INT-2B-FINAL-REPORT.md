# INT-2B final report — Pass A + B + C complete

**Closed**: 2026-04-21
**Budget**: 17 of 25 commits consumed — 8 in reserve, unused.
**Gate**: `make test-all` held 357 passed / 3 skipped across every
commit. Phase 5.5 smoke: flaky (pre-existing; see §5 below).

## 1. Scope executed

| Pass | Goal | Commits | Range |
|---|---|---|---|
| A (INT-2 items) | 4 gated refactors | 4 | d816ea6 → 1e14c0f |
| Gate docs | progress-5, progress-10 | 2 | eaf688f, cf79654 |
| B.1 | root README rewrite | 1 | 0da692e |
| B.2 | docs sweep plan | 1 | 1fe51cf |
| B.3 | delete 1 orphan CV | 1 | 0921ea5 |
| B.4 | batch status-note append to 10 drifted docs | 1 | d7f3f51 |
| B.5 | merge 3 chaos/capacity templates → 1 | 1 | bee68a9 |
| B.6 | security docs pointing to live code | 1 | ba43467 |
| B.7 | link integrity + close runbook-sweep-TICKET | 1 | d22970c |
| B.last | prune sweep plan | 1 | 329d084 |
| C.1 | clear 3 ruff dead findings in tests/ | 1 | 2c1d6df |
| C.2 | evidence-based dormant re-audit + TODO(phase-7) markers | 1 | b57298c |
| C.3 | config-drift audit annotation | 1 | 0b645f2 |
| **Total** | | **17** | |

## 2. Forbidden-zone compliance

Zero edits landed in any of the declared forbidden zones:
- `src/kycai/agents/agent_loop.py`
- `src/kycai/agents/tool_executor.py`
- `src/kycai/agents/system_prompts.py` (2 residual ERA001 findings
  left in place per brief)
- `src/kycai/agents/router_heuristic.py`
- `src/kycai/agents/tool_definitions.py`
- `src/kycai/security/*` (added no code; docs referenced only)
- model config overlays, LiteLLM config, Mihomo config

## 3. Material changes by area

### Code (src/)
- `src/kycai/tools/sandbox.py` — +7 lines, docstring TODO(phase-7) marker
- `src/kycai/tools/voice.py` — +6 lines, docstring TODO(phase-7) marker
- All Pass A code changes from INT-2 phase (redis bind, dep bounds,
  CoinGecko retry, eval skip-on-null, metrics counter, scaffold
  markers) were committed during the gated brief.

### Tests
- `tests/unit/test_eval_skip.py` — unused var removed (-13 / +4 lines)
- `tests/integration/test_phase_5_3_e2e.py` — comment rewritten (0 net)
- `tests/test_crypto_tokens.py` — stale noqa dropped (0 net)

### Docs (docs/)
- Net: −3 files, +11 status-notes, 1 merged document, full Phase 6A
  reality markers
- Root README rewritten from pre-Phase-5 state to shipped-today state
- Security docs now point to `src/kycai/security/{guardrails,quotas,
  audit}.py` as the live surface

### Audit (audit/)
- New: `progress-10.md`, `INT-2B-FINAL-REPORT.md` (this file)
- Pruned: `docs-sweep-plan.md` (temporary)
- Annotated: `config-drift.md` (resolution status)

## 4. Dormant-module decisions

Evidence-based grep re-audit corrected the INT-1 ticket:

**Wired in, not dormant** (left untouched):
- `zeroclaw/` — imported from main.py + telegram/zeroclaw_commands.py
  + 10 dedicated test files
- `workspace/manager.py` — covered by test_workspace_security.py
- `telegram/streaming.py` — 3 dedicated test files
- `telegram/{subscription,referral_commands}.py` — have tests/ files

**Truly dormant, marked with TODO(phase-7)**:
- `tools/sandbox.py` (86 LOC) — 0 callers, 0 tests
- `tools/voice.py` (43 LOC) — 0 callers, 0 tests

**Owner decision still pending** in
[`docs/ops/dormant-modules-TICKET.md`](../docs/ops/dormant-modules-TICKET.md):
keep as Phase 7+ landing zones, or delete. No code deleted
unilaterally.

## 5. Regression verification

### `make test-all`

```
357 passed, 3 skipped, 892 warnings in ~8.3s
```

Held after every commit. Same baseline as INT-2 closure (0da692e and
before).

### Phase 5.5 smoke

Two runs during Pass C closure:
- Run 1 (post-B.last): 6/6 pass
- Run 2 (post-C.3): 3/6 pass

Failing cases on Run 2:
- `weather:Казани` — bot returned news about traffic incidents
  instead of temperature (extraction empty)
- `crypto:биткоина` — bot quoted $108k-$112k range; CoinGecko ground
  truth $75.9k; delta 42%
- `crypto:ETH` — agent loop ran out of iterations

**Root cause is pre-existing flakiness documented in prior audit
observations** (see 2402: "Phase 5.5 Smoke Flaky: 3/6 on Second Run vs
5/6 First Run — Three Distinct Failure Modes" from 2026-04-20).
Nothing in Passes B or C touched the agent loop, tool executor,
system prompts, or search providers — all forbidden-zone or dormant
code. The flakiness is a real Phase 5.5 bug but out-of-scope for
INT-2B and should be tracked separately.

### Phase 6A eval

Not re-run this pass. Last reading from INT-2 (2026-04-20): 82.4% on
34 scored cases (6 skipped when CoinGecko flaked), above the
baseline−10pp alert threshold.

## 6. What landed that was NOT in the original INT-2 brief

Pass B+C surfaced a more accurate dormant-module picture than the
INT-1 audit produced. The INT-1 table over-counted dormant modules
by confusing "0% unit-suite coverage" with "0 callers"; five modules
had been mislabeled. The updated ticket is now a correct reference
for the future Phase 7 scope call.

## 7. Residual items (left for owner / future passes)

1. **Dormant-module owner decision** — keep vs delete for:
   `tools/sandbox.py`, `tools/voice.py`, `events/`, `mcp/`,
   `multimodal/`, `temporal/`. All six carry TODO(phase-7) markers
   today.
2. **2 ERA001 findings in `system_prompts.py`** (forbidden zone).
   Address during any future pass that unlocks that file.
3. **Phase 5.5 smoke flakiness** — 3 distinct failure modes:
   city-weather extraction degradation, crypto-price snippet quality,
   agent-loop iteration cap. Requires actual agent-loop work; opens
   a real ticket beyond INT-2B scope.
4. **Phase 6B (memory)** — unblocked by INT-2B closure. Safe to
   greenlight.

## 8. Budget remainder

- 17 commits consumed out of 25 hard cap
- 8 commits reserved and unused
- Net code footprint change: +13 lines code (docstrings only),
  +~200 lines docs (status notes), -97 lines docs (merged templates),
  -14 lines orphan file

## 9. Closure signature

INT-2B is closed per the original brief's success criteria:
- [x] three-pass sequence (A + B + C) executed
- [x] < 25 commits
- [x] zero forbidden-zone edits
- [x] `make test-all` held green across every commit
- [x] progress gates at 5 and 10
- [x] final report with honest regression disclosure

Phase 6B greenlight awaiting user acknowledgment.
