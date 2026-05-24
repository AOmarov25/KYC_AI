# CI Hygiene Post-mortem — 2026-04 (INT-1 finding)

## What happened

During INT-1 audit, `pytest tests/unit/` ran to completion and revealed
2 FAILING tests in `tests/unit/test_tenancy.py`. They referenced
pre-f7c9e48 per-user TPM budget values (20_000) while the production
code had been bumped to 200_000 in Phase 5.4.

Closures of Phase 5.4, 5.5, and 6A all reported "350+/350+ green"
without catching this. Either tests were run with a narrow `-k` filter,
from a stale virtualenv, or the tenancy file was inadvertently excluded.

## Impact

**Low**. The asserts were numerical (budget constants), not behavioural.
Production behaviour was correct (live users had their keys updated via
`/key/update` during Phase 5.4). But the process gap would have hidden
a real regression if one landed.

## Fix applied

INT-1 commit `67c1250` aligned test expectations to the current budget
constants. No production-code change needed.

## Prevention (landed INT-2 commit 4)

1. **Makefile target `make test-all`** runs the FULL unit suite with
   no filters, excluding only `@pytest.mark.live` (network-dependent).
2. **Closure reports MUST cite `make test-all` output verbatim**, not a
   summary count.
3. *(Optional)* Pre-commit hook to block commits if any unit test fails.

## What closure reports must say going forward

- Exact command used (`make test-all` or `pytest tests/unit/ -q`)
- Total collected / passed / failed / skipped / errored
- Any `@pytest.mark` filters applied (should be `not live` only)

## Example (acceptable closure snippet)

```
$ make test-all
Running FULL unit test suite (no filters, excluding @live only)
357 passed, 3 skipped, 892 warnings in 8s
```

## What's NOT acceptable

- "Tests: 350+/350+ green" with no command cited
- Selective `-k some_pattern` filter in the CI transcript
- Running tests from a different venv than production dependencies
