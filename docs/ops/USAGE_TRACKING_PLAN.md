# Usage Tracking & Virtual Keys — Plan (Phase 5.1)

Status: **Design / research complete, awaiting approval for implementation gates.**

## 1. Current state (from research, 2026-04-20)

### Infrastructure

- **LiteLLM proxy** is connected to Postgres `kycai` DB and has 57 tenancy tables
  created by Prisma on startup (`LiteLLM_VerificationToken`, `LiteLLM_UserTable`,
  `LiteLLM_TeamTable`, `LiteLLM_BudgetTable`, `LiteLLM_EndUserTable`,
  `LiteLLM_DailyUserSpend`, `LiteLLM_DailyTeamSpend`, `LiteLLM_SpendLogs`, etc.).
- All 57 tables were provisioned correctly. **None are populated** — we've been
  running single-tenant with master key.

### Spend tracking baseline

```
total SpendLogs rows:   1,048
total_tokens logged:    18,617
distinct models:        8
distinct api_keys:      4
distinct user values:   1  (empty string — effectively 0)
distinct end_user:      0
distinct team_id:       1  (empty string — effectively 0)
window:                 2026-04-19 19:45 → 2026-04-20 04:27 (~ 9 h)
```

Top api_key × model combos: 907 / 1048 rows are `litellm-internal-health-check`
(Prometheus blackbox prober). Real traffic = ~140 rows over 9 h.

### KycAI code

- `src/kycai/llm/lite_client.py:29` — `AsyncOpenAI(api_key=settings.litellm_master_key)`.
  Every call uses master key. No per-request override.
- `src/kycai/agents/bot_agent.py` — accepts `tid: int` (Telegram user ID)
  internally but does NOT forward it to LLM calls. No `user=` param,
  no `metadata` with `user_api_key_alias` etc.
- `src/kycai/db/models.py:68` — `User` table already has `telegram_id` uniquely
  indexed. Easy extension point for a `litellm_virtual_key` column.
- `src/kycai/zeroclaw/service.py:39` — ZeroClaw provisioner receives master key
  as config. Already anticipates per-tenant isolation but hasn't wired it.

### LiteLLM config posture

`litellm-config.yaml` has **no** `general_settings.allow_user_auth`, no
per-team budget defaults, no `enforced_params`. Everything is wide-open on
master key.

### Conclusion

Zero user attribution in production. All billing / capacity questions
("who's this traffic from?") currently answer "the bot, always". Everything
is ready DB-schema-wise; we just haven't wired the code.

---

## 2. Target state

### Identity model

```
Telegram user (tid)  1 ─── 1  users.id (Postgres, existing)
                              │
                              └── 1 ─── 1  users.litellm_virtual_key_id  (NEW column)
                                          │
                                          └── LiteLLM_VerificationToken (hash stored server-side)
```

Everyone starts in a single **team "default"**. ZeroClaw spawns will get their
own team ("zeroclaw-<tid>") in Phase 5.2 — this phase only provisions the
team + per-user keys.

### Budgets (starting values, tune later)

| Unit | Limit | Rationale |
|---|---|---|
| team "default" max_parallel_requests | 16 | matches current Blackwell sustained capacity |
| team "default" TPM | 100_000 | Qwen3.6 ≈ 150 t/s × 3 replicas |
| team "default" RPM | 120 | 2 requests/second |
| per-user TPD | 1_000_000 | ~ 50 long conversations/day, enough for Pro |
| per-user RPM | 20 | hard ceiling for one user (abuse guard) |
| per-user RPD | 500 | stops loops |

These live in `LiteLLM_TeamTable.max_*` and `LiteLLM_VerificationToken.tpm_limit`.
Free/Pro tariff mapping stays in `plans.py` (existing) — when plan changes,
we re-PATCH the LiteLLM key.

### Metadata fields

Every request carries:
```python
extra_body={
  "user": "tg:<telegram_user_id>",        # -> LiteLLM_SpendLogs.user
  "metadata": {
    "tags": ["plan:<free|pro>", "source:telegram"],
    "user_api_key_alias": f"tg:{tid}",
  },
}
```

This lets us query `SELECT "user", SUM(spend) FROM LiteLLM_SpendLogs GROUP BY 1`
and get exactly who burned what.

---

## 3. Migration plan

Three gates, one commit each, test + healthcheck between.

### Gate 1 — provisioning (new users + backfill)

1. **Alembic migration** `0003_add_litellm_virtual_key.py`:
   ```sql
   ALTER TABLE users ADD COLUMN litellm_virtual_key_id text UNIQUE;
   ALTER TABLE users ADD COLUMN litellm_team_id text;
   ```
   Both nullable — existing users stay without a key until migration populates.

2. **New module** `src/kycai/llm/tenancy.py`:
   - `ensure_team(name="default")` — idempotent `POST /team/new` w/ budgets
   - `ensure_user_key(user: User) -> str` — idempotent `POST /key/generate` bound to team
   - Encrypted at rest: key value stored via existing `TOKEN_ENCRYPTION_KEY`
     (cryptography.fernet pipeline from `kycai/crypto/secret_store.py`)

3. **Provisioning trigger**: `profile.service.get_or_create_user` — when a new
   `User` row is inserted, schedule a background task to call `ensure_user_key`.
   Backfill script for existing users: `scripts/dr/backfill_litellm_keys.py`
   (reuses `scripts/` convention).

4. **Backward compat**: if provisioning fails, column stays NULL; requests
   fall through to master key (current behaviour). Logs a warning.

### Gate 2 — route through user key

1. `lite_client._client()` becomes `_client(api_key=None)` — returns a new
   `AsyncOpenAI` pointing at the same base URL but with the user's key.
   Clients cached per-key via `functools.lru_cache(maxsize=1024)` so we don't
   recreate httpx pools every call.

2. `handle_auto` / `handle_role` / `handle_streaming` / `handle_reasoning`
   get a new kwarg `api_key: str | None = None`. When set: use that key.
   When absent: fallback to master key (backward compat for bg workers,
   prefetch scripts, ZeroClaw service).

3. Every bot handler that has `tid` available (ai_commands.py /ask /code /think,
   handlers.py text_handler) looks up `user.litellm_virtual_key_id` (decrypt)
   and passes it through. `user=` + `metadata.user_api_key_alias` set in the
   request body so SpendLogs attribute correctly even if someone inspects the
   raw DB.

4. Error path: if user key is **budget-exceeded** (HTTP 400, error code
   "BudgetExceededError"), the handler catches it and returns a human message
   to the user instead of a generic "⚠️ ошибка LLM". If the key is unknown
   to LiteLLM (drift), same — refresh it once via Gate-1 logic.

### Gate 3 — observability

1. **Grafana** — new panels on existing `LiteLLM Proxy — KyC` dashboard:
   - "Top 10 users by spend (24 h)" — table, source `litellm_spend_metric_total` aggregated by `user` label (LiteLLM already emits this dimension).
   - "Requests per team (5 m rate)" — timeseries with team legend.
   - "Active users (24 h, unique `user` labels)" — stat panel.

2. **Alertmanager rule** `prometheus/rules/litellm_tenancy.yml`:
   ```
   - alert: UserUsageSpike
     expr: |
       sum by (user) (rate(litellm_total_tokens_metric_total[5m]))
       > 10 *
       avg_over_time(
         sum by (user) (rate(litellm_total_tokens_metric_total[5m]))[1h:5m]
       )
     for: 3m
     severity: warning
   ```

3. **SQL view** `v_user_daily_spend` — materialised on `LiteLLM_DailyUserSpend`
   for quick CLI access (`scripts/billing/top_users.py`).

---

## 4. Risks & mitigations

| Risk | Mitigation |
|---|---|
| **Key provisioning latency** (~50-100 ms POST to /key/generate) | One-time per user, cached in `users` table. First message after `/start` is ~300 ms slower — acceptable. |
| **SpendLogs growth** | LiteLLM supports `general_settings.maximum_spend_logs_retention_period`. Start with 90d. Cron prune script in `scripts/dr/`. |
| **Mid-conversation budget hit** | Gate 2 error path shows user-friendly "вы достигли лимита на сегодня, лимит сбросится в 00:00 UTC" instead of 500. Plan config toggles the budget per tariff. |
| **Master-key leak via fallback** | Log every fallback at WARN with `user.id` + reason. Alert if > 5 % of requests fall back. Aim for 99 %+ proper attribution. |
| **Alembic migration time** | One ALTER TABLE on `users` + zero data rewrite — sub-second even on prod DB. No downtime. |
| **LiteLLM DB explode under ZeroClaw** | Per-instance team = still 1 row in TeamTable. Budgets enforced per-team, not globally — no multi-tenant noisy-neighbour. |

---

## 5. Success criteria

- [ ] Every Telegram user who has sent a message after Gate-1 merge has a row
  in `LiteLLM_VerificationToken` (`SELECT COUNT(*)` > 0 within an hour of first
  use).
- [ ] `SELECT DISTINCT "user" FROM "LiteLLM_SpendLogs" WHERE "startTime" > now() - interval '1h'`
  returns > 1 distinct value once real traffic hits.
- [ ] Grafana "Top 10 users by spend" panel shows concrete Telegram IDs.
- [ ] Existing 82 tests still pass (65 unit + 17 integration).
- [ ] +5–10 new unit tests for `tenancy.py` (mocked LiteLLM admin API).
- [ ] +1–2 integration tests that spin up a throwaway key, send a request,
  verify the SpendLogs row has the expected `user` attribution.

---

## 6. Out of scope (Phase 5.2+)

- Billing / payment integration (LiteLLM spend dollars → Telegram Stars accounting)
- User-facing rate-limit UX ("you hit your limit" message — Gate 2 lands the
  server-side enforcement, but the UX copy/flow is a separate epic)
- Multi-region quota pools (multi-host LiteLLM scale-out)
- Content filter on abliterated outputs (separate concern — see `CLAUDE.md` § Hard NOs)
- ZeroClaw per-instance team (Phase 5.2 — extends the model built here)

---

## Landed

The per-user virtual-key / team-budget tenancy plan landed in
Phase 5.1 (commits `da2a4a0` and onward). See
`src/kycai/llm/tenancy.py` and Phase 5.1 commit history for the
shipped form; current budgets in `tenancy.USER_BUDGETS` are:
`tpm_limit=200000, rpm_limit=60, max_budget=$5/24h`.
