# INT-2B progress gate — 10 commits in, Pass A + Pass B closed

## Commits 6..13

```
329d084  docs(audit): remove temporary docs-sweep plan (Pass B.last)
d22970c  docs(ops): close runbook-sweep ticket + fix stale ref (Pass B.7)
ba43467  docs(security): add status notes pointing to live code (Pass B.6)
bee68a9  docs(ops): merge 3 thin planning templates (Pass B.5)
d7f3f51  docs: batch status-note append to 10 drifted docs (Pass B.4)
0921ea5  docs: delete stray docs/cv_ml_experience_ru.md (Pass B.3)
1fe51cf  docs(plan): comprehensive docs sweep plan (Pass B.2)
eaf688f  docs(audit): INT-2B progress gate at commit 5
```

Pass B executed in 8 commits (B.1 + B.2 + B.3 + B.4 + B.5 + B.6 +
B.7 + B.last). Plan-execute-close-prune loop held.

## `make test-all`

```
357 passed, 3 skipped, 892 warnings in 8.26s
```

Held green after every commit. Tenancy assertions stable since commit
67c1250.

## Phase 5.5 smoke

Fresh run after Pass B.last: **6/6 pass**.

- weather:Казани        Δ 1.0 °C (tolerance ± 3)
- weather:Нью-Йорке     Δ 1.5 °C
- crypto:биткоина       rel_delta 0.15% (tolerance ± 5%)
- crypto:ETH            rel_delta 0.18%
- list:uncensored-llms  no all-caps invention tokens
- sources_hygiene       2 URLs, 0 search-page leaks

## Docs footprint change

Before Pass B: 67 markdown files under `docs/` (excluding archive/).
After Pass B:
- 4 deleted: 3 merged into 1 + 1 orphan CV
- 1 created: capacity-and-chaos-planning.md (merged)
- 10 updated: status-note-appended to drifted docs
- 2 updated: security docs with live-code pointers
- 1 rewritten: root README.md (156 LOC, Phase 6A reality)

Net: -3 files, +~200 LOC explanatory status notes, 0 broken internal
links (Python scan clean, ignoring 1 false-positive inside code span).

## Commit budget

| Pass | Spent | Cumulative |
|---|---|---|
| Pass A (INT-2 items) | 4 | 4 |
| Gate docs | 2 | 6 |
| Pass B.1 README | 1 | 7 |
| Pass B.2 plan | 1 | 8 |
| Pass B.3 delete | 1 | 9 |
| Pass B.4 update-10 | 1 | 10 |
| Pass B.5 merge | 1 | 11 |
| Pass B.6 security | 1 | 12 |
| Pass B.7 links | 1 | 13 |
| Pass B.last prune | 1 | 14 |

**14 of 25 consumed. 11 remain for Pass C + final report.**

## Pass C queue

From audit/dormant-modules-TICKET.md + audit/ruff-dead.txt:

1. **zeroclaw/** (~300 LOC, 0% coverage, 0 external callers) — evidence-
   based decision: keep with TODO(phase-7) marker, OR delete. Grep
   first: any import paths from kycai to zeroclaw? From tests?
2. **workspace/manager.py + tools/sandbox.py + tools/voice.py +
   telegram/streaming.py** — same question, smaller modules.
3. **telegram/subscription.py (24%) + referral_commands.py (22%)** —
   partial coverage, not zero. Keep flag.
4. **ruff dead findings** (audit/ruff-dead.txt) — unused imports /
   dead variables already surfaced in INT-1. Apply remaining fixes.
5. **Residual config drift** — docker-compose.*.yml / .env.example
   cross-check.

Budget estimate: 5-7 Pass C commits + 1 final report.

## Phase 6B remains BLOCKED until INT-2B closes.
