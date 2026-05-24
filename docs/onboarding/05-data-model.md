# 05 — Data Model

> **Last updated:** 2026-04-23 · **Applies to:** `c3d0042`+ (alembic head `0013_subscription_events`)

## Overview

One Postgres DB (`kycai` on user `kycai`). SQLAlchemy 2.x async ORM.
All models in a single file: [src/kycai/db/models.py](../../src/kycai/db/models.py) (~970
lines). Migration numbering is monotonic 4-digit with slug:
`0001_init_schema.py` through `0013_subscription_events.py`.

The Base declarative lives in [src/kycai/db/base.py](../../src/kycai/db/base.py).

Redis holds transient state only (rate-limit counters, plan cache,
conflict-resolution payload stash). No source-of-truth data in Redis.

## Tables — by domain

### Identity & access

| Table | Purpose |
|---|---|
| `users` | One row per Telegram user. Holds `telegram_id` (unique), `plan` (enum `user_plan` with values `free`, `pro`), `role` (enum `user_role`: `admin`, `user`), `litellm_virtual_key_id`, `last_seen_at`, `created_at`. |
| `user_profiles` | Optional extended profile (display name, locale). |
| `user_settings` | Per-user preferences (model preference, voice enabled, etc.). |
| `user_access` | `user_access_status` enum (pending/approved/denied) for admin-gated access flows. |
| `user_api_keys` | Phase 11: hashed `ck_live_…` keys. Columns: `key_prefix` (20), `key_hash` (SHA-256 hex), `scopes` (pg `text[]`), `expires_at`, `revoked_at`. Partial indexes for active-only lookup. |
| `admin_audit_log` | Admin actions audit trail. |

### Vault (Phase 8–10)

| Table | Purpose |
|---|---|
| `user_notes` | Markdown notes. `user_id` + `slug` (unique composite), `title`, `body`, `folder` (Phase 10A), `revision` (int, bumped per write). Phase 10A added soft-delete via `deleted_at`. |
| `note_chunks` | Phase 8B: RAG-ready chunks. FK to `user_notes`. Columns include `embedding` (pgvector `vector(1024)` — HNSW indexed), `content`, `chunk_index`. |
| `note_links` | Phase 10B: wikilink adjacency. FK pairs (source, target). |
| `note_revisions` | Phase 10C: per-write snapshot. FK to `user_notes`, `revision_num`, `body`, `created_at`. Pruned by tier limit (`revisions_limit` in PLANS). |

### Billing & commerce

| Table | Purpose |
|---|---|
| `billing_plans` | Plan catalog: `code` (unique), `price_minor` (cents), `currency`, `active`. Phase 12 seeded with `free`, `pro`. |
| `billing_invoices` | Phase 11: invoice ledger. `user_id`, `plan_id`, `status` (pending/paid/expired/cancelled/refunded), `amount_minor`, `currency`, `issued_at`, `due_at`, `paid_at`. |
| `billing_transactions` | Phase 11: webhook payment events. Unique on `(provider, provider_tx_id, from_address)` for idempotency. |
| `subscriptions` | Phase 11: current-state subscription row. `plan` varchar, `started_at`, `expires_at`, `active`. |
| `subscription_events` | Phase 12: audit log of plan transitions. `event_type` (plan_upgraded / plan_downgraded / plan_changed / plan_expired / plan_renewed), `old_plan` / `new_plan` varchar(32), `event_metadata` jsonb, FK to users (CASCADE) and billing_invoices (SET NULL). |

### Referrals (Phase 5C)

| Table | Purpose |
|---|---|
| `user_referral_codes` | One code per user. `referral_code` (unique), `is_active`. |
| `referrals` | Edge between referrer and referee. `status` enum (pending/qualified/rejected/blocked). Unique on referee (one user can only be referred once). |
| `referral_rewards` | Pro-days granted. `idempotency_key` unique to prevent double-crediting. |

### Infrastructure

| Table | Purpose |
|---|---|
| `apscheduler_jobs` | APScheduler state. **7 rows expected** — this is an invariant. |
| `alembic_version` | Alembic's head tracking. One row, `version_num` = current head. |
| `embeddings` | Generic embedding table (not vault-specific; older). Phase 8B's pgvector data lives in `note_chunks`. |

## Key relationships

```mermaid
erDiagram
  users ||--o{ user_notes : owns
  users ||--o{ user_api_keys : holds
  users ||--o{ billing_invoices : paid
  users ||--o{ subscription_events : audit
  users ||--o| subscriptions : current

  billing_plans ||--o{ billing_invoices : priced_by
  billing_invoices ||--o{ billing_transactions : settled_by
  billing_invoices ||--o{ subscription_events : triggered

  user_notes ||--o{ note_chunks : indexed
  user_notes ||--o{ note_revisions : history
  user_notes ||--o{ note_links : source
  user_notes ||--o{ note_links : target

  users ||--o| user_referral_codes : has
  user_referral_codes ||--o{ referrals : used_in
  referrals ||--o{ referral_rewards : earns
```

Mermaid source: [diagrams/data-model.md](diagrams/data-model.md).

## Migration numbering

| File | Ships |
|---|---|
| `0001_init_schema.py` | users, apscheduler_jobs, admin_audit_log, user_access |
| `0002_expand_auth_audit_usage_billing.py` | user_profiles, user_settings, billing_plans, billing_invoices, billing_transactions, subscriptions |
| `0003_billing_tx_from_address.py` | billing_transactions.from_address + uniqueness |
| `0004_referrals_init.py` | user_referral_codes, referrals |
| `0005_referral_rewards.py` | referral_rewards |
| `0006_users_litellm_keys.py` | users.litellm_virtual_key_id |
| `0007_user_notes.py` | Phase 8A: user_notes |
| `0008_note_chunks.py` | Phase 8B: note_chunks + pgvector HNSW |
| `0009_user_notes_folder.py` | Phase 10A: user_notes.folder |
| `0010_note_links.py` | Phase 10B: note_links (wikilinks) |
| `0011_note_revisions.py` | Phase 10C: note_revisions |
| `0012_user_api_keys.py` | Phase 11A: user_api_keys |
| `0013_subscription_events.py` | Phase 12: subscription_events + plan catalog seed |

**Head as of this doc:** `0013_subscription_events`. Verify with:

```bash
docker exec kyc-postgres-1 psql -U kycai -d kycai \
  -tAc "SELECT version_num FROM alembic_version"
```

## Redis key schema

Keys are namespaced by purpose. Not exhaustive — grep
[src/kycai/rate_limit/limiter.py](../../src/kycai/rate_limit/limiter.py)
for the full list.

| Pattern | Purpose | TTL |
|---|---|---|
| `rate:rpm:{tid}` | Per-minute request counter (chat) | 60s |
| `rate:rpd:{tid}` | Per-day request counter (chat) | until midnight UTC |
| `rate:tpd:{tid}` | Per-day token counter (chat) | until midnight UTC |
| `rate:vault_api:rpm:{subject}` | Per-minute `vault_api` counter | 60s |
| `rate:vault_api:burst:{subject}` | Sliding-window burst guard (10s) | 10s |
| `plan:{tid}` | Cached user plan value | 1h |
| `vault:ops:{tid}:{YYYY-MM-DD}` | Vault write ops per day | 48h |
| `vault:conflict:{tid}:{note_id}` | Pending user-body payload for merge-conflict resolution | 10m |

Subject for API-key auth is `key:{api_key_uuid}`; for JWT auth it's
`tid:{telegram_id}`.

## Key invariants

- **`apscheduler_jobs` has exactly 7 rows.** Growing to 8+ is fine when
  a new job ships. Dropping below 7 is an incident.
- **`alembic_version` has exactly one row.**
- **No cross-user data leaks.** Every query on `user_notes`,
  `billing_invoices`, `user_api_keys`, `subscription_events` filters
  by `user_id`. Tests cover this (`test_tenancy.py`, cross-user
  isolation tests in the commerce flow).
- **`billing_plans.code` is unique.** Seeds are idempotent via
  `ON CONFLICT (code) DO NOTHING`.
- **`billing_transactions` unique on `(provider, provider_tx_id, from_address)`** — prevents double-crediting from webhook retries.

## See also

- [07-business-logic.md](07-business-logic.md) — how tiers + rate limits + vault limits read this schema
- [10-dr-and-incidents.md](10-dr-and-incidents.md) — DB restore procedure
- [diagrams/data-model.md](diagrams/data-model.md) — larger ERD sketch
- [src/kycai/db/models.py](../../src/kycai/db/models.py) — authoritative SQLAlchemy source
