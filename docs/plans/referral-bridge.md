# Referral Bridge: beta-bot → main bot

**Status:** approved 2026-04-29
**Scope:** technical plumbing only — business rules (rewards, gating, qualification triggers) remain a separate iteration.
**Backup tag:** `pre-referral-bridge-2026-04-29`

## Goal

User enters a referral code in beta-bot during onboarding; that code follows the
issued access-code into main bot, where it is applied automatically when the
user activates the access-code. A `/ref` command in main bot covers the case
where the user came in some other way and wants to enter the code directly.

## Non-goals

- No reward issuance changes (`qualify_referral` stays where it is).
- No flip of `referral_enabled` for `/referral`/`/invite`. Bekend writes ref
  records; UI for invitations stays gated until business launch.
- No anti-abuse beyond the existing "one referral per referee" constraint.

## Architecture

```
┌────────────┐   /ref CODE    ┌──────────────────┐  /admin/referrals/validate
│  beta-bot  │ ─────────────► │  main bot API    │ ◄─── preflight check
│  (Postgres │                │  (Postgres main) │
│   beta)    │                │                  │
│            │   GET /admin/codes/new            │
│            │ ?referral_code=XXXX&secret=...    │
│            │ ────────────────────────────────► │  mints AccessCode row with
│            │                                   │  pending_referral_code col
│            │ ◄── 25-char access-code           │
│            │     DM'd to user                  │
└────────────┘                                   │
                                                 │
        user pastes 25-char code into main bot   │
                                                 ▼
        activate_code() → user.plan=enterprise
                       → if pending_referral_code: ReferralService.apply_code()
                       → pending_referral_applied_at = NOW()
```

## Phase 0 — snapshot

- `git tag pre-referral-bridge-2026-04-29`
- Snapshot main + beta DBs via `scripts/pre_rebuild_snapshot.sh` (or equivalent).
- Tag images: `kycai-telegram` and `kyc-beta-bot`.

## Phase 1 — main-bot schema (alembic 0030)

`src/kycai/db/alembic/versions/0030_access_code_referral.py`

```sql
ALTER TABLE access_codes
  ADD COLUMN pending_referral_code VARCHAR(32) NULL,
  ADD COLUMN pending_referral_applied_at TIMESTAMPTZ NULL;
```

Mirror on `AccessCode` ORM in `src/kycai/db/models.py`.

## Phase 2 — admin API extensions

### 2.1 `GET /api/v1/admin/codes/new`
Add optional query param `referral_code: str | None`. Normalised
`.strip().upper()` and persisted on the new `AccessCode` row via
`mint_code(..., pending_referral_code=...)`.

### 2.2 `GET /api/v1/admin/referrals/validate`
New route. Same `ADMIN_API_SECRET` gate as `/admin/codes/new`. Query: `code`.
Returns `{exists: bool}` (no telegram_id leakage). 401 on bad secret, 200
otherwise. Used by beta-bot for preflight UX.

### 2.3 `mint_code` in `kycai.access.codes`
New kwarg `pending_referral_code: str | None = None`. Writes to the new column.

## Phase 3 — apply on activation

In `activate_code` (after `code.current_uses += 1`, before `log_attempt`):

```python
if code.pending_referral_code and code.pending_referral_applied_at is None:
    try:
        await ReferralService().apply_code(
            session, user, code.pending_referral_code
        )
        code.pending_referral_applied_at = now
    except ValueError as exc:
        log.info(
            "access.codes.referral_apply_skipped",
            reason=str(exc),
            code_id=str(code.id),
        )
```

**Refactor:** `ReferralService.apply_code` currently calls `session.commit()`
inside. Move commit to caller (matches `activate_code`'s convention). Same for
`ensure_referral_code`. Update existing `/referral` and `/invite` handlers to
commit explicitly.

## Phase 4 — main-bot UI

### 4.1 `/start ref_XXXX` deep-link
In `onboarding.py::handle_start`, parse `message.text.split(maxsplit=1)`. If
the payload starts with `ref_`, store the code on the FSM state:
`await state.update_data(pending_referral_code=ref_code)`. When the user later
redeems an access code, read it from FSM and call `apply_code`.

### 4.2 `/ref CODE` command
`src/kycai/telegram/referral_commands.py` — add `@router.message(Command("ref"))`.
Always available (not gated by `referral_enabled` — that flag governs *outgoing*
invitation UI, not inbound code entry).

Behaviour:
- If user has no active plan and no access-code yet → store code on FSM, show
  "OK, теперь активируй access-code".
- If user already has a `Referral` row with `referee_user_id == user.id` →
  "уже применён".
- Else → call `apply_code` directly.

Errors mapped to readable Russian messages.

## Phase 5 — beta-bot

### 5.1 Schema (auto-migration in `app/db.py::_migrate`)

```sql
CREATE TABLE IF NOT EXISTS pending_referrals (
  tid BIGINT PRIMARY KEY REFERENCES users(tid) ON DELETE CASCADE,
  referral_code TEXT NOT NULL,
  validated BOOLEAN NOT NULL DEFAULT FALSE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
```

### 5.2 UX flow (`app/bot.py`)

On first `/start`:
- If user already has issued_code → unchanged behaviour.
- Else → show inline keyboard: `[Ввести реф-код] [Пропустить]`.
  - "Пропустить" → original `_check_and_issue` path.
  - "Ввести реф-код" → ack + ask for `/ref CODE`.
- `/start ref_XXXX` deep-link → same as `/ref`, skips the prompt.
- `/ref CODE` → call `/api/v1/admin/referrals/validate`. If exists → upsert
  `pending_referrals(tid, code, validated=true)` and continue to subscription
  check. If not → ask to retry or skip.

### 5.3 Pass to mint
`KycApiClient.create_code(referral_code: str | None)` — sends as query param.
Caller (`_issue_code`) reads from `pending_referrals` for the user's tid.

### 5.4 DM message
Add: "Реферальный код учтён, бонусы активируются после активации в @KyCAI_bot."
(only when ref was passed).

## Phase 6 — tests

Main bot (`tests/unit/`):
- `test_admin_codes_referral_param.py`
- `test_admin_referrals_validate.py`
- `test_access_code_referral_apply.py`
- `test_referral_command.py` (`/ref` happy/sad paths)
- `test_start_ref_payload.py`
- `test_referral_service_caller_commit.py` (refactor regression)

Beta-bot (minimal — current beta-bot has no test suite):
- `tests/test_pending_referrals.py`
- `tests/test_kyc_api_referral_param.py`

## Phase 7 — deploy

1. `alembic upgrade head` via `scripts/pre_rebuild_snapshot.sh` flow.
2. `docker compose up -d --force-recreate kyc-telegram` + `kyc-api-blue`/`kyc-api-green`.
3. Smoke: `curl '…/api/v1/admin/codes/new?secret=…&referral_code=TESTXXXXX'` → 200, column populated.
4. `docker compose -f beta-bot/docker-compose.yml up -d --build`.
5. Manual end-to-end: beta `/start` → `/ref FAKE` (reject) → `/ref REAL` (accept) → channel sub → access-code DM → main bot redemption → `referrals` table has new `pending` row.

## Phase 8 — out of scope (business)

- Reward qualification triggered by first paid subscription event.
- Flip `referral_enabled` and announce `/invite`.
- Per-tier reward scaling.

## Open questions (decided 2026-04-29)

| Q | Decision |
|---|----------|
| Code format compatibility | Existing 10-char upper-case format from `ReferralService._new_code()` is fine. |
| `max_uses > 1` access-codes | Pending ref-code applies only to the first redeemer. Documented behaviour. |
| Self-referral on apply | Swallow silently in `activate_code`; do not fail activation. |
| Anti-abuse rate limit | None for now — Phase 8 concern. |
