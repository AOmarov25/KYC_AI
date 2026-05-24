# INT-2B progress gate — 5 commits in

## Commits 1..5

```
0da692e  docs(readme): rewrite root README for Phase 6A reality (Pass B.1)
1e14c0f  chore(int-2): CI hygiene + Phase 7+ scaffold markers + deferred tickets
2c91bb8  feat(eval): CoinGecko retry-with-backoff + skip-on-null (INT-2 #3)
265574c  chore(deps): upper bounds on aiogram/pydantic/httpx/sqlalchemy (INT-2 #2)
d816ea6  fix(infra): bind redis:6379 to loopback only (INT-2 #1)
```

Pass A closed at 4 commits (bundled commit 4+5 per original brief's
"either is fine, atomic" allowance). Pass B opened with README rewrite.

## `make test-all`

```
357 passed, 3 skipped, 892 warnings in 8.26s
```

## Phase 5.5 smoke

Last run: **6/6 pass** (`adbb796` reference baseline still holds post
Pass A + commit 5).

## Remaining estimate

- Pass B: docs-sweep-plan + 4-6 execution commits + plan deletion
  ~ **6-8 more commits**
- Pass C: dormant-module cleanup + ruff dead cleanup + config residue
  ~ **3-5 more commits**

Total projection: 5 (now) + 7 (B) + 4 (C) = **~16 commits**. Well
under 25 cap.
