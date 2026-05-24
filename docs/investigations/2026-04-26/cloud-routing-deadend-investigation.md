# Cloud-routing dead-end investigation — 2026-04-26 06:10 UTC

## Executive summary
Cloud escalation is being **blocked at the pre-call budget gate** for the
operator's admin tid (44823716): admin spent **$0.948 of the $1.00 daily
cap** on 7 cloud calls between 03:22-04:08 UTC, and the **$0.10 race-window
reservation** in `auto_router_hook.py:1002` (`_race_reservation = 0.10`) trips
`daily_cap_would_exceed` because remaining ≈ $0.052 < $0.10. Every admin
reasoning query from this user since 04:08 UTC has fallen back to local
silently. **Proposed change: lower `_race_reservation` to ≤ $0.05 OR raise
admin daily cap, OR reset today's spend tally.**

## Empirical evidence

### Live budget snapshot
```
user_id=b012d7a2-... (telegram_id=44823716, admin) 
   used_today_usd = 0.9481 
   used_month_usd = 1.0941 
   reset_day      = 2026-04-26   (today — no day-roll)
user_id=cb0b3d4c-... (telegram_id=931625009, admin)
   used_today_usd = 2.3448 (but reset_day=2026-04-25 → day_rolled=true → treated as 0.0)
   used_month_usd = 2.3448
```

### Live budget gate decisions (run inside proxy container)
```
check_budget(tid=44823716, daily_cap=1.0, monthly_cap=30.0, est=0.10) 
  → allowed=False, remaining=$0.0519, reason="daily_cap_would_exceed"
check_budget(tid=931625009, daily_cap=1.0, monthly_cap=30.0, est=0.10) 
  → allowed=True,  remaining=$1.0,    reason="ok"
```

### Cloud calls today (cloud_call_log)
Operator admin `b012d7a2-...`: 7 calls between 03:22-04:08 UTC, all
`or-sonnet-4`, total **$0.948**. Last call at **04:08:56 UTC**. Other admin:
zero calls today.

### Scoring computation (live, in proxy)
Reasoning category, admin tier, budget=$1.0, COST_PENALTY_FACTOR=2.0:
```
kus-reasoning   q=78 +15 -5(latency)        = 88
or-deepseek     q=80               -0       = 80
or-sonnet-4     q=92               -6       = 86
or-deepseek-r1  q=86 -5(latency)   -1       = 80
or-glm-air      q=76               -0       = 76
or-grok-fast    q=78               -0       = 78
or-glm-46       q=87               -0       = 87
or-kimi-k2      q=85               -0       = 85
or-gemini-pro   q=90               -2       = 88
or-gpt5         q=92               -2       = 90  ← scorer winner
PICK ⇒ or-gpt5
```
Scoring math is correct: `or-gpt5` (90) does outscore `kus-reasoning` (88),
so the operator's expectation in the brief is right (modulo the kus-reasoning
arithmetic in commit 704d311 message which said "88" — actual code yields 88
due to the latency penalty `>5000`, kus-reasoning p50=8000ms).

### Synthetic curl probe (master key, metadata.tier=admin, tid=444444444)
Returned local Qwen reasoning_content, not cloud — but this confirms
`_extract_tier()` reads `user_api_key_dict.metadata.tier`, NOT request
body `metadata`. Master-key calls collapse to `tier=api_100`
(via `_ADMIN_ROLES` branch at auto_router_hook.py:486-487) which still
allows reasoning, but `caller_tid=444444444` ∉ `self._admin_tids` so the
`is_admin_canary` gate fails — cloud-promotion path is skipped entirely.
This is irrelevant to the bug (real bot calls use user virtual keys), but
explains why the synthetic probe didn't trigger cloud either.

### Real virtual-key metadata (verified in DB)
```
key_alias=tg:44823716   metadata.tier=admin  telegram_id=44823716   ✓
key_alias=tg:931625009  metadata.tier=admin  telegram_id=931625009  ✓
```
admin_sync correctly populated `metadata.tier=admin` on both admin keys.

## Confirmed gate
**`/opt/kyc/src/kycai/routing/auto_router_hook.py:1002-1013`**
combined with **`/opt/kyc/src/kycai/llm/cloud_budget.py:205-208`**

```python
# auto_router_hook.py:1002
_race_reservation = 0.10
...
decision = await _CHECK_BUDGET(
    caller_tid=caller_tid,
    daily_cap_usd=daily_cap,        # 1.00 for admin
    monthly_cap_usd=monthly_cap,    # 30.00
    estimated_cost_usd=_race_reservation,  # 0.10
)
...
if decision is not None and not decision.allowed:
    # logs cloud_budget.blocked, falls through to local
```

```python
# cloud_budget.py:205-208 — Phase E.8 race-window guard
if estimated_cost_usd > 0.0 and remaining < estimated_cost_usd:
    return BudgetDecision(False, remaining, "daily_cap_would_exceed")
```

For tid 44823716: remaining = 1.00 − 0.9481 = $0.0519 < $0.10 → blocks.
This blocks ALL cloud escalation for the operator until either (a) day
rolls over, or (b) reservation is lowered below $0.052.

## Falsified hypotheses

1. **(H1) Phase B.3 cloud-promotion path never reached.** FALSIFIED. Path
   reached, scorer correctly picks `or-gpt5`, but budget gate (line 1013)
   short-circuits before `_PICK_CLOUD_AWARE_MODEL`.
4. **(H4) ROUTER_COST_PENALTY env not picked up.** FALSIFIED. Live import
   in proxy container reports `COST_PENALTY_FACTOR=2.0`.
5. **(H5) Tier resolution failing.** FALSIFIED. Admin virtual keys
   correctly carry `metadata.tier=admin` (verified in
   `LiteLLM_VerificationToken` table). Phase E.12 fix (TIER_MATRIX["admin"])
   is in effect.
6. **(H6) Local bonus too strong.** FALSIFIED. With current
   COST_PENALTY=2.0 + reasoning latency penalty, kus-reasoning=88,
   or-gpt5=90 — cloud DOES win the scorer. Operator's expectation matches.

## Confirmed hypotheses
2. **(H2) Budget gate killing it.** CONFIRMED for tid 44823716.
3. **(H3) `estimated_cost_usd` race-window check too aggressive.** CONFIRMED.
   The $0.10 conservative reservation (auto_router_hook.py:1002) is 10% of
   admin's daily cap — once admin has spent more than $0.90, every further
   call is rejected even when the actual call would cost a fraction of $0.10.

## Side-finding — silent failure
The `cloud_budget.blocked` log line (auto_router_hook.py:1016) emits at
INFO level but is not appearing in `docker logs kyc-litellm-proxy-1`.
LiteLLM's stdout JSON formatter doesn't seem to be propagating the
`kycai.routing.auto_router_hook` logger. This made the bug invisible —
the gate correctly blocks, records prometheus metric `record_block`, but
the operator-visible signal disappears. Worth a follow-up to wire the
logger to the proxy stdout handler.

Suggested check (post-investigation): `kycai_cloud_budget_blocks_total`
prometheus counter (defined in cloud_budget.py via `record_block`) —
should be non-zero. Confirms the gate has been firing.

## Proposed change options (do NOT apply — operator decides)

### Option A — lower race-window reservation to $0.05 (smallest change)
**File**: `auto_router_hook.py:1002`  `_race_reservation = 0.10` → `0.05`
- Pro: minimal, restores cloud routing immediately for admin who has
  $0.052 remaining
- Con: $0.05 may still block at >95% spend; doesn't fix the design tension
  (a 10%-of-cap reservation makes the cap effectively 90%)
- Cost: 1-line edit, force-recreate proxy
- Risk: low — race-window double-spend now bounded to $0.05 instead of
  $0.10; for $1 cap that's 5% over-spend in worst case

### Option B — make reservation proportional to remaining ($0.05 OR 5% of remaining, whichever smaller)
**File**: `auto_router_hook.py:1002-1009`
- Pro: scales gracefully across tiers (pro $0.20/day, ent/admin $1, future
  $5+); never blocks above ~95% headroom
- Con: more code, needs unit test, slightly weaker race protection at low
  spend (but absolute over-spend stays ≤$0.05)
- Cost: ~10 lines + test
- Risk: low

### Option C — reset today's spend tally for tid 44823716
**SQL**: `UPDATE user_cloud_budget SET used_today_usd=0 WHERE user_id='b012d7a2-...';`
- Pro: instant relief, no code change
- Con: doesn't fix the structural problem — operator hits cap again and
  gate blocks again the same way
- Cost: one DB update
- Risk: low (just resets a counter) but creates data inconsistency vs
  cloud_call_log (still shows $0.948 of cost incurred)

### Option D — raise admin daily cap to $5
**File**: `plans.py:211`  `"daily_cap_usd": 1.00` → `5.00`
- Pro: gives admins headroom; aligns with admin role being unmetered for
  testing
- Con: looser cost control — a misbehaving admin agent loop could burn
  $5/day in cloud spend
- Cost: 1-line edit
- Risk: medium (cost exposure)

### Option E — add explicit `raise_estimated_cost_under_remaining` guard
Skip the race-reservation when `remaining < race_reservation` AND there are
no in-flight calls in last N seconds. More complex; not recommended unless
B is insufficient.

## Working-tree state
```
git status -- src/kycai/routing src/kycai/llm/cloud_budget.py 
   src/kycai/config/plans.py src/kycai/access/admin_sync.py
→ no changes
```
All edits to routing/budget files: **none made during investigation**.
Pre-existing untracked + modified files (per git status at session start)
are unrelated to this investigation. No diag log lines added to revert.

## Recommended next step
Operator confirms which option to apply. Fastest sane fix is **Option B**
(proportional reservation) — addresses both immediate symptom and the
design issue that a $0.10 fixed reservation effectively eats 10% of the
admin daily cap. Option A is a 30-second tactical fix if Option B is
deferred. Option C is needed if operator wants cloud to resume routing
TODAY for tid 44823716 regardless of which code change ships (since the
$0.948 spend persists until tomorrow's day-roll at 00:00 UTC).
