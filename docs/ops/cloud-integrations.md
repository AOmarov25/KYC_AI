# Cloud Integrations — Ops Runbook

Operational playbook for the 6-provider cloud-integrations track
(Drive / Dropbox / OneDrive / Box / GitHub / Slack).  Phase I8
closure — companion to `docs/plans/cloud-integrations.md`.

## 0. Feature flags

| Env var | Purpose | Default |
|---|---|---|
| `CLOUD_INTEGRATIONS_ENABLED` | Master kill-switch.  When `false` every slash command, OAuth callback, and ingest cycle short-circuits. | `false` |
| `OAUTH_<PROVIDER>_CLIENT_ID` / `_CLIENT_SECRET` | Per-provider OAuth app credentials.  Empty values mean `/connect <provider>` shows "not configured". | empty |
| `CLOUD_OAUTH_REDIRECT_BASE_URL` | Public HTTPS base for the redirect-flow callback page. | `https://api.kycai.net/oauth/v1/callback` |
| `TELEGRAM_BOT_USERNAME` | Used to construct `tg://resolve?domain=...` deep-links from the OAuth landing page. | empty |

Flip without restart: every handler checks the flag at call time.

## 1. Production rollout sequence

Once OAuth apps are registered (see §9 of `docs/plans/cloud-integrations.md`):

1. Push provider credentials to the **green** `.env` (Vault or
   docker secret — never commit).
2. `CLOUD_INTEGRATIONS_ENABLED=true` on green; recreate the green bot
   container so the lifespan task picks up the new ingest worker.
3. Connect each provider as an admin user — verify `/connect <provider>`
   completes and `/clouds` lists the new connection.
4. Smoke-test one tool per provider:
   * `drive_list`, `drive_read` of a test doc, `drive_write` of a
     scratch file.
   * `dropbox_list`, `read`, `write`, `search`.
   * `onedrive_list`, `read`, `write`, `search`.
   * `box_list`, `read`, `write`, `search`.
   * `github_repo_list`, `file_read`, `issue_create` (close after).
   * `slack_channels`, `messages_read` of a test channel,
     `message_send` to a private test channel.
5. Subscribe a small folder via `/ingest add gdrive <folder-id>` and
   confirm `/ingest list` shows it syncing within 1-2 min.
6. Soak 48 h on green with admin-only test users.  Check Grafana panels:
   * `cloud_token_refresh_total{outcome="error"}` must stay flat.
   * `cloud_ingest_lag_seconds` must stay under 1 h on average.
   * `cloud_api_latency_seconds` p99 under 5 s.
7. Flip on blue, soak 24 h, mark `cloud-integrations-v1` tag.

## 2. Metrics + dashboards

Prometheus surface (`/metrics`):

| Metric | Type | Labels | Use |
|---|---|---|---|
| `cloud_oauth_state_active` | gauge | — | Pending OAuth flows.  Spike → user-flow break. |
| `cloud_token_refresh_total` | counter | `provider`, `outcome` | Refresh attempt rate.  `outcome="error"` → revoked tokens. |
| `cloud_api_calls_total` | counter | `provider`, `operation`, `outcome` | Per-method call volume. |
| `cloud_api_latency_seconds` | histogram | `provider`, `operation` | Latency distribution. |
| `cloud_ingest_lag_seconds` | gauge | — | Max overdue-by for ingest subs. |

Grafana dashboard: import via the standard "New Dashboard from
JSON" flow; UID `cloud-integrations` is reserved.  Panels:

1. Connection count per provider (PromQL: `sum by (provider) (cloud_connections_active)` — populated by the `/admin clouds stats` cronjob, NOT a built-in metric in V1; add via cron + push-gateway if needed).
2. Refresh success/error rate stacked by provider.
3. API call rate + error rate by (provider, operation).
4. p50 / p95 / p99 latency by provider.
5. Ingest lag gauge.

## 3. Alerts (Alertmanager YAML stubs)

```yaml
- alert: CloudIngestStalled
  expr: cloud_ingest_lag_seconds > 86400
  for: 30m
  labels:
    severity: warning
    component: cloud-integrations
  annotations:
    summary: "No cloud ingest cycle in 24h"
    runbook: "https://internal/runbooks/cloud-integrations#stalled"

- alert: CloudTokenRefreshFailing
  expr: |
    sum by (provider) (
      rate(cloud_token_refresh_total{outcome="error"}[30m])
    )
    /
    sum by (provider) (
      rate(cloud_token_refresh_total[30m])
    ) > 0.05
  for: 30m
  labels:
    severity: warning
    component: cloud-integrations
  annotations:
    summary: "Refresh-token failure rate > 5% for {{ $labels.provider }}"
    runbook: "https://internal/runbooks/cloud-integrations#refresh-failing"
```

## 4. Incident playbooks

### 4.1 Refresh token failures (rate > 5%)

Symptom: `CloudTokenRefreshFailing` firing.

1. Identify provider from the alert label.
2. Check `cloud_connections.last_error` for the most recent rows of
   that provider:
   ```sql
   SELECT user_tid, last_error, updated_at
   FROM cloud_connections
   WHERE provider = '<provider>' AND status = 'error'
   ORDER BY updated_at DESC
   LIMIT 20;
   ```
3. Categorise:
   * `invalid_grant` / `Token has been revoked` → user-side action.
     The user must `/disconnect` then `/connect` again.  No ops fix
     needed.
   * `unauthorized_client` / `invalid_client` → **provider app
     credential rotated or revoked.**  Check the OAuth app dashboard
     for the provider; ensure the `OAUTH_<PROVIDER>_CLIENT_*` env
     values still match.
   * `redirect_uri_mismatch` → someone edited the provider app's
     redirect URI without updating `CLOUD_OAUTH_REDIRECT_BASE_URL`,
     or vice versa.  Re-align both.

### 4.2 Ingest lag > 24 h

Symptom: `CloudIngestStalled` firing.

1. Check the worker task is alive in the running bot container:
   ```
   docker exec kyc-bot-green-1 \
     python3 -c "import asyncio,sys; ..."
   ```
   Easier: look for the log line `cloud_ingest.starting` near
   container start.
2. Check for poison-pill subs:
   ```sql
   SELECT id, resource_kind, resource_label, error_count, last_error
   FROM cloud_ingest_subscriptions
   WHERE error_count > 5
   ORDER BY error_count DESC;
   ```
   Mass-pause noisy subs:
   ```sql
   UPDATE cloud_ingest_subscriptions
   SET status = 'error'
   WHERE error_count > 10;
   ```
3. Bounce the worker by recreating the bot container; the lifespan
   task restarts and resets all in-flight errors to a clean state.

### 4.3 OAuth app credential rotation

Steps to rotate `OAUTH_<PROVIDER>_CLIENT_SECRET` without downtime:

1. Create the new secret on the provider's developer console.  Most
   providers allow multiple secrets per app — keep the old one alive.
2. Push the new value to `.env` on green; recreate the green container.
3. Verify new `/connect <provider>` works for a fresh user.
4. Existing users continue working — they use stored refresh tokens,
   not the client secret.
5. Push to blue, recreate.
6. Revoke the old secret on the provider's console.

### 4.4 Compromised refresh token in DB

If a refresh token leak is suspected (e.g. encryption key compromise):

1. Rotate `TOKEN_ENCRYPTION_KEY` per the standard procedure (the
   rotation chain in `config/settings.py` re-encrypts on next use).
2. Revoke all connections via admin SQL or bulk command:
   ```sql
   UPDATE cloud_connections SET status = 'revoked';
   ```
3. Notify affected users via DM (write a one-shot admin script that
   walks `users` and sends a "please reconnect" message).
4. Optionally call each provider's revoke endpoint (best-effort —
   our local row is authoritative).

## 5. Admin commands

```
/admin clouds stats
/admin clouds revoke <TID> <provider>
```

Only admins (`ADMIN_TELEGRAM_IDS` env) can run these.

## 6. Capacity notes

Refresh token storm: at 100 users × 6 providers = 600 tokens.  Most
providers ship 1h access-token TTL → 600 refreshes/hour worst case.
The factory uses lazy refresh (only on use) + a 60s leeway, so the
practical refresh rate is far lower (only the providers + users
actively being called pay the cost).

Provider rate limits (relevant ceilings):
* Google Drive — 1000 QPS default; safe for any plausible user base.
* Dropbox — 1200 req/min/user; safe.
* OneDrive — 10k req/min/app; safe.
* Box — 1000 req/min; safe.
* **GitHub — 5000 req/hour authenticated.**  Tight when many users
  ingest large repos.  Monitor `cloud_api_calls_total{provider="github"}`.
* **Slack — tier-2 methods 20/min/workspace.**  V1 ingest of a busy
  workspace can hit this — keep poll intervals ≥ 5 min for Slack
  subs.

## 7. Reverting

`CLOUD_INTEGRATIONS_ENABLED=false` + recreate.  Tools self-disable
(`error: 'disabled'`), the ingest worker exits cleanly, OAuth callback
returns the templated error page.  No DB rollback required to disable.

To fully roll back to pre-cloud-integrations state, revert the
feature branch merge commit; the down migrations (0032 → 0031 → 0030)
drop the integrations + chunks schema cleanly.
