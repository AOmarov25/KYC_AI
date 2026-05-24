# 07 — Business Logic

> **Last updated:** 2026-04-23 · **Applies to:** `c3d0042`+

What the product actually does, tier by tier, feature by feature.

## Tiers

Source of truth: [src/kycai/config/plans.py](../../src/kycai/config/plans.py).

| | Free | Pro | ZeroClaw | Enterprise |
|---|---|---|---|---|
| **Price** | $0 | $30/mo | $100/mo | custom |
| **Chat RPM** | 10 | 60 | ∞ | ∞ |
| **Chat RPD** | 5/day | ∞ | ∞ | ∞ |
| **Chat TPD** | 50,000 | 500,000 | ∞ | ∞ |
| **Vault notes** | 50 | 2,000 | 5,000 | ∞ (soft 10k) |
| **Note size** | 64 KB | 256 KB | 512 KB | 1 MB |
| **Note ops/day** | 100 | 5,000 | 20,000 | ∞ |
| **Retention** | 30 days | 30 days | 30 days | 90 days |
| **Revisions/note** | 5 | 50 | 100 | ∞ |
| **Coder model** | ✗ | ✓ | ✓ | ✓ |
| **Voice** | ✗ | ✓ | ✓ | ✓ |
| **Sandbox** | ✗ | ✓ | ✓ | ✓ |
| **RAG** | ✗ | ✓ | ✓ | ✓ |
| **History messages** | 20 | 50 | 100 | 500 |
| **vault_api RPM** | 60 | 600 | 6,000 | ∞ |
| **vault_api RPD** | 1,000 | 20,000 | 200,000 | ∞ |
| **vault_api TPD** | 100,000 | 2,000,000 | 20,000,000 | ∞ |

**Today only `free` and `pro` are DB-settable** (UserPlan Postgres
enum). ZeroClaw / Enterprise exist in PLANS config + rate-limit maps
but `/subscribe` falls back to "contact us" until the enum is
extended in a future migration.

## Rate limits — the three counters

Chat and public API are tracked separately. Each runs three windowed
counters:

- **RPM** — requests per minute, 60s fixed window.
- **RPD** — requests per day, resets at midnight UTC (approximately —
  TTL set at creation).
- **TPD** — tokens per day.

### Burst guard (public API only)

Above RPM/RPD/TPD, `/api/v1/*` adds a **sliding 10-second burst
guard** that catches thundering-herd patterns. A Free tier client
doing 10 req/s for 6 seconds would pass the minute-grained RPM check
(60 req fits in the budget) but trip the burst guard at 60 req in
10s. Implemented in
[src/kycai/rate_limit/limiter.py](../../src/kycai/rate_limit/limiter.py).

### Unlimited semantic

In PLANS config, `None` and `0` both mean "unlimited — skip the
check". Enterprise uses `None` for `vault_api` limits to make the
intent explicit. Vault limits use `-1` for unlimited (mirrors Phase 8
convention). Helpers in `plans.py` (`get_vault_limit`,
`get_vault_api_limits`) normalise.

## Vault feature matrix

| Feature | Free | Pro+ |
|---|---|---|
| Notes CRUD | ✓ | ✓ |
| Folders | ✓ | ✓ |
| Wikilinks (`[[note-slug]]`) | ✓ | ✓ |
| Revisions / rollback | ✓ (5) | ✓ (50+) |
| RAG (semantic search) | ✗ | ✓ |
| Embedding re-index | N/A | automatic on write |
| Hybrid search (semantic + BM25 + RRF) | ✗ | ✓ |
| Conflict resolution UI | ✓ | ✓ |
| Public API access | ✓ | ✓ (higher limits) |

## API key system

[src/kycai/api/api_keys.py](../../src/kycai/api/api_keys.py) +
[src/kycai/db/models.py — UserApiKey](../../src/kycai/db/models.py).

- **Format:** `ck_live_<32 url-safe chars>`.
- **Prefix cache:** first 12 chars (`ck_live_abcd`) stored on the row
  for UI display.
- **Hash:** SHA-256 hex, unique index.
- **Plaintext:** **never persisted**. Shown once at creation, nowhere
  else. `/api_key new` in the bot and `POST /api/v1/api-keys` in the
  HTTP API both obey this.
- **Scopes:** `vault:read`, `vault:write`, `vault:admin`. API keys
  **cannot** carry `ops:*` scopes (those are JWT-only — prevents
  privilege escalation from the public key surface).
- **Revocation:** sets `revoked_at`; row stays for audit. Active-only
  index excludes revoked rows (fast lookup).
- **Expiry:** optional `expires_at`; NULL means never-expires.

## Billing flow

Full sequence in [02-architecture.md §Data flow](02-architecture.md#data-flow--one-invoice-cycle-phase-12).

1. User picks tier in Telegram → `/subscribe` handler creates a
   `billing_invoices` row with `status=pending` via
   `BillingService.create_invoice`.
2. User sends USDT to the displayed wallet address.
3. Payment provider POSTs to
   `api.kycai.net/api/billing/webhooks/usdt` with HMAC signature.
4. `usdt_webhook` in [api/billing.py](../../src/kycai/api/billing.py)
   validates:
   - `payments_usdt_enabled` is true
   - signature via `PaymentWebhookVerifier`
   - timestamp within ±300s skew (`verify_timestamp_window`)
   - destination wallet matches env
   - confirmations ≥ required threshold
5. `BillingService.confirm_payment`:
   - inserts `billing_transactions` row (unique on
     provider+tx_id+from_address for idempotency)
   - marks invoice `status=paid`, sets `paid_at`
   - calls `handle_invoice_paid` from `tier_upgrade.py`
6. `handle_invoice_paid`:
   - checks user already on target plan (idempotent replay shortcut)
   - else delegates to `upgrade_user_tier` → mutates `users.plan`,
     inserts `subscription_events` row, increments
     `kycai_plan_upgrades_total` metric
   - fires `notify_plan_upgraded` DM via aiogram (best-effort)
7. User sees "Оплата получена! Free → Pro" in Telegram.

Retry semantics: provider may retry the webhook up to
`PAYMENTS_WEBHOOK_RETRY_MAX_ATTEMPTS`. Each retry either:
- Re-fires on an already-paid invoice → `handle_invoice_paid`
  short-circuits via same-plan check, no duplicate event.
- Hits a `provider_tx_id` collision at `billing_transactions` insert
  → caught as `IntegrityError`, returns `idempotent_replay=true`.

## User lifecycle

1. **First /start** — no prior record. Bot runs `get_or_create_user`,
   provisions a LiteLLM virtual key via `kycai.tenancy`, creates
   `users` row at `plan=free`.
2. **Uses /note, /ask, etc.** — each handler opens a session and
   records activity; rate-limit counters bump in Redis.
3. **Hits quota** — middleware returns error message pointing at
   `/upgrade` or `/subscribe`.
4. **Subscribes** — see billing flow above. `users.plan` transitions
   to `pro`, a `subscription_events` row records the change.
5. **Generates API key** — `/api_key new` or `POST /api/v1/api-keys`.
   Integrates the public API surface with the same user identity.
6. **Cancels / expires** — current code has no automated
   cancellation. Refund/cancellation flow is Phase 13+ scope; today
   operator manually UPDATEs `users.plan = 'free'` if needed.

## Referral system (current state)

[src/kycai/referrals/service.py](../../src/kycai/referrals/service.py)
and `/api/referrals/*`. Partial implementation:

- `user_referral_codes` table — each user gets a unique code via
  `/invite`.
- `referrals` table — records referrer → referee edges, status
  transitions (pending → qualified on first payment).
- `referral_rewards` table — awards pro-days with idempotent inserts.
- `qualify_for_referee` hooked into payment webhook (runs after
  `confirm_payment` commits).
- **Not yet user-surfaced** — no admin dashboard, no leaderboard, no
  redemption UX.

Roadmap: Phase 13+ surface `/invite` and `/invite_stats` with proper
UX, expose admin counters on the Phase 9 business dashboard.

## Subscription events

Every tier transition emits a `subscription_events` row via
`upgrade_user_tier`. Event types:

- `plan_upgraded` — new tier ranks higher than old (by PLANS
  dict order)
- `plan_downgraded` — new ranks lower
- `plan_changed` — same rank or unknown
- `plan_expired` — reserved for future auto-expire cron
- `plan_renewed` — reserved for recurring billing

Query examples:

```sql
-- Last 10 events for a user
SELECT created_at, event_type, old_plan, new_plan, event_metadata
FROM subscription_events
WHERE user_id = ? ORDER BY created_at DESC LIMIT 10;

-- Churn watch: plan_downgraded in last 7 days
SELECT user_id, old_plan, new_plan, event_metadata
FROM subscription_events
WHERE event_type = 'plan_downgraded'
  AND created_at > NOW() - INTERVAL '7 days';
```

## See also

- [05-data-model.md](05-data-model.md) — all tables referenced above
- [06-request-flow.md](06-request-flow.md) — how a bot command exercises this logic
- [11-security-model.md](11-security-model.md) — deeper API-key + HMAC detail
