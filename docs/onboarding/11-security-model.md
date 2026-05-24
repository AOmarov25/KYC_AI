# 11 — Security Model

> **Last updated:** 2026-04-23 · **Applies to:** `c3d0042`+

## Authentication paths

Three user-identity mechanisms. Each is used in distinct contexts.

### 1. Telegram identity (bot commands)

- Trust boundary: aiogram has already verified the Telegram update
  signature by the time a handler runs. `message.from_user.id`
  is trusted.
- All bot commands implicitly authenticate via this.
- User record (if absent) auto-created by
  `kycai.profile.service.get_or_create_user`.

### 2. JWT (bot-spawned API sessions)

- Config: `API_AUTH_MODE=jwt`, `API_JWT_SECRET`, `API_JWT_ISSUER`,
  `API_JWT_AUDIENCE`.
- Minted by the bot when a session needs to "hand off" to the HTTP
  API (e.g., WebSocket-like interactions in ZeroClaw).
- Carries `ops:*` scopes (admin-only surfaces). **API keys can never
  mint `ops:*`** — privilege escalation guard.
- Short-lived (typically minutes to an hour).
- Verified in [src/kycai/api/auth.py](../../src/kycai/api/auth.py).

### 3. API keys (public API)

- Format: `ck_live_<32 url-safe chars>` (Stripe-style).
- Storage: SHA-256 hex digest in `user_api_keys.key_hash` (unique index).
- Plaintext shown once at creation, never persisted. The
  `/api_key new` bot command and `POST /api/v1/api-keys` both honour
  this — the response body contains the full key exactly once.
- Display prefix `ck_live_abcd` (first 12 chars) cached on the row
  for UI ("which key did I create?") without exposing the secret.
- Scopes: `vault:read`, `vault:write`, `vault:admin`.
- Revocation: `revoked_at` timestamp; active-only partial index
  `ix_user_api_keys_user` excludes revoked rows.
- Expiry: optional `expires_at`.

Detection: `kycai.api.api_keys.is_api_key_format(token)` branches
between the JWT and API-key verify paths in `auth.py`.

## Authorisation — user isolation

Every query that can touch per-user data filters by `user_id`. The
test `tests/unit/test_tenancy.py` verifies this across core modules.
The pattern:

```python
stmt = select(UserNote).where(
    UserNote.user_id == ctx.user.id,
    UserNote.deleted_at.is_(None),
)
```

FastAPI dependencies (`authorize`) hang the authenticated user off
`ctx.user`. Handlers pass `ctx.user.id` into service calls. Services
enforce the WHERE clause. **Never** trust a `user_id` from the
request body.

## API key scopes

| Scope | Grants | Notes |
|---|---|---|
| `vault:read` | GET on `/api/v1/notes`, `/folders`, `/revisions`, `/search`, `/me` | Default minimum |
| `vault:write` | POST/PUT/PATCH/DELETE on vault resources | Common pairing with `vault:read` |
| `vault:admin` | `/api/v1/api-keys` CRUD (list / create / revoke own keys) | Needed for self-service key management |
| `billing:write` | POST `/api/billing/invoices` | Reserved for internal / admin tooling |
| `ops:*` | Administrative endpoints | **JWT-only — API keys never carry this** |

## Secret management

- `.env` at `/opt/kyc/.env` — canonical runtime config.
- `.env.example` committed — schema reference.
- `.env` gitignored per repo policy + CLAUDE.md hard-NO.
- `pydantic-settings` loads + validates at startup; missing
  required secrets raise `ConfigurationError`.
- Per-user LLM credentials (LiteLLM virtual keys) live in Vault
  (HashiCorp), retrieved via `kycai.tenancy`.
- Backup of `.env` before any edit: Phase 11.5.2 established the
  pattern `cp .env .env.phase-<N>-backup-<timestamp>`.

## HMAC on payment webhooks

[src/kycai/billing/webhook.py](../../src/kycai/billing/webhook.py):

- `PaymentWebhookVerifier(secret).sign(payload_bytes)` → SHA-256 HMAC
  hex of the raw body.
- `verify(payload_bytes, signature_hex)` — constant-time compare via
  `hmac.compare_digest`.
- Signature passed in header `X-Signature`; transaction id in
  `X-Tx-ID`.
- `verify_timestamp_window(ts)` — rejects callbacks >300s stale, also
  rejects >300s in the future (clock-skew tolerance).
- `retry_delay_seconds(attempt)` — exponential backoff 2^(attempt-1)
  capped at 300s. Provider respects `retry_after_seconds` in our
  response.

Additional defence-in-depth in
[src/kycai/api/billing.py](../../src/kycai/api/billing.py)
`usdt_webhook`:
- `payments_usdt_enabled` feature flag (defaults false)
- Expected wallet comparison (signature alone could be valid but
  targeting wrong address)
- Confirmation threshold (waits for ≥N blockchain confirmations before
  treating as paid)
- `provider_tx_id` unique with `from_address` for idempotency

## Rate limiting as defence-in-depth

Even authenticated requests are capped by tier. Layered:

- Per-minute fixed-window RPM
- Per-day fixed-window RPD + TPD
- Sliding 10s burst guard (public API only — catches thundering-herd)

Rate-limit errors return 429 (HTTP) or a Russian-language message
(Telegram). See [07-business-logic.md §Rate limits](07-business-logic.md#rate-limits--the-three-counters).

## Known security considerations

### 1. Bus-factor on tunnel infrastructure

Phase 11.5.2 shipped runbook templates for the operator-managed
cloudflared host + Cloudflare account, but those templates have
placeholder fields until the operator fills them. Until that happens,
**only the operator can diagnose an `api.kycai.net` outage**. See
[docs/dr/runbooks/tunnel-infrastructure.md](../dr/runbooks/tunnel-infrastructure.md).

### 2. Mihomo DNS hijack on Alex1

The host runs Mihomo with fake-IP DNS sinkholing any public
hostname. This is **why Alex1 cannot honestly probe its own
`api.kycai.net`** — the lookup returns `198.18.0.150`. For tests or
diagnosis, use the DoH+`--resolve` bypass or a non-Mihomo client.

### 3. tiktoken BPE download at module import

`kycai.vault.chunker` calls `tiktoken.get_encoding("cl100k_base")`
at import time, which fetches a BPE blob from
`openaipublic.blob.core.windows.net`. Mihomo intercepts DNS and
causes a ConnectTimeout → container dies → crash loop. The Phase
11.5 api-v1 service adds `dns: [1.1.1.1, 8.8.8.8]` at the compose
level to bypass. Blue/green had this bug — documented in the
decommission log; if ever revived, the DNS override is mandatory.

### 4. Abliterated models have no content filter

The active models (reasoning + chat) are abliterated — safety filters
removed. Any user-facing surface must either disclaim or add a
content filter (the latter is planned, not implemented). See
CLAUDE.md hard-NO.

### 5. Telegram trust boundary is weak

Telegram verified the message at their edge, but they've been known
to have session-theft stories. A future phase could layer a
per-action confirmation step for high-risk ops (tier downgrade,
API-key deletion).

### 6. Backups are not encrypted at rest

`pg_dump` output → disk → rsync to Alex2. Both hosts are assumed
trusted. A mis-configured mirror to untrusted storage would leak
user data. Rotation plan: add GPG encryption before offsite sync;
not done today.

## Incident response for security events

Per [10-dr-and-incidents.md §Escalation Tier 4](10-dr-and-incidents.md):

1. **Rotate immediately** — don't wait for approval.
2. Revoke compromised tokens (Cloudflare API, GitHub, VPS provider,
   LiteLLM master key).
3. Log in `logs/security-incident-<date>.md`.
4. Notify operator on their return; do not block on their approval
   for active rotations.

## See also

- [07-business-logic.md](07-business-logic.md) — full API-key lifecycle
- [10-dr-and-incidents.md](10-dr-and-incidents.md) — security-event escalation tier
- [CLAUDE.md](../../CLAUDE.md) — hard-NOs (secrets, abliterated disclaimer, force-push)
