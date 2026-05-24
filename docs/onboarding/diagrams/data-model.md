# Data Model — Postgres Schema

> Mermaid source for the ERD in [05-data-model.md](../05-data-model.md).

```mermaid
erDiagram
  users ||--o{ user_profiles : "1..0/1"
  users ||--o{ user_settings : "1..0/1"
  users ||--o{ user_access : "status"
  users ||--o{ user_notes : "owns"
  users ||--o{ user_api_keys : "issues"
  users ||--o{ billing_invoices : "billed"
  users ||--o{ subscription_events : "audit"
  users ||--o| subscriptions : "active"
  users ||--o| user_referral_codes : "has"
  users ||--o{ referrals : "referrer"
  users ||--o{ referrals : "referee"
  users ||--o{ referral_rewards : "earns"

  billing_plans ||--o{ billing_invoices : "priced_by"
  billing_invoices ||--o{ billing_transactions : "settled_by"
  billing_invoices ||--o{ subscription_events : "triggered"

  user_notes ||--o{ note_chunks : "chunked_into"
  user_notes ||--o{ note_revisions : "history"
  user_notes ||--o{ note_links : "source"
  user_notes ||--o{ note_links : "target"

  user_referral_codes ||--o{ referrals : "used_in"
  referrals ||--o{ referral_rewards : "earns"

  users {
    uuid id PK
    bigint telegram_id UK
    user_plan plan "enum: free, pro"
    user_role role "enum: admin, user"
    uuid litellm_virtual_key_id
    timestamptz created_at
    timestamptz last_seen_at
  }
  user_notes {
    uuid id PK
    uuid user_id FK
    text slug "unique per user"
    text title
    text body
    text folder
    int revision
    timestamptz deleted_at
    timestamptz created_at
  }
  note_chunks {
    uuid id PK
    uuid note_id FK
    int chunk_index
    vector embedding "pgvector HNSW"
    text content
  }
  note_revisions {
    uuid id PK
    uuid note_id FK
    int revision_num
    text body
    timestamptz created_at
  }
  note_links {
    uuid id PK
    uuid source_note_id FK
    uuid target_note_id FK
  }
  user_api_keys {
    uuid id PK
    uuid user_id FK
    varchar name
    varchar key_prefix
    varchar key_hash UK "SHA-256"
    text_array scopes
    timestamptz expires_at
    timestamptz revoked_at
  }
  billing_plans {
    uuid id PK
    varchar code UK "free, pro, ..."
    int price_minor "cents"
    varchar currency
    bool active
  }
  billing_invoices {
    uuid id PK
    uuid user_id FK
    uuid plan_id FK
    varchar status "pending/paid/..."
    int amount_minor
    timestamptz issued_at
    timestamptz paid_at
  }
  billing_transactions {
    uuid id PK
    uuid invoice_id FK
    varchar provider
    varchar provider_tx_id "UK triple"
    varchar from_address "UK triple"
    int amount_minor
    varchar status
  }
  subscriptions {
    uuid id PK
    uuid user_id FK
    varchar plan
    timestamptz started_at
    timestamptz expires_at
    bool active
  }
  subscription_events {
    uuid id PK
    uuid user_id FK
    uuid invoice_id FK "SET NULL"
    varchar event_type
    varchar old_plan
    varchar new_plan
    jsonb event_metadata
    timestamptz created_at
  }
  user_referral_codes {
    uuid user_id PK_FK
    varchar referral_code UK
    bool is_active
  }
  referrals {
    uuid id PK
    uuid referrer_user_id FK
    uuid referee_user_id FK "UK"
    varchar referral_code
    referral_status status
  }
  referral_rewards {
    uuid id PK
    uuid referral_id FK
    uuid user_id FK
    varchar reward_type
    int reward_value
    varchar idempotency_key UK
  }
```

## See also

- [../05-data-model.md](../05-data-model.md) — prose walkthrough + Redis schema + invariants
- [src/kycai/db/models.py](../../../src/kycai/db/models.py) — authoritative ORM
