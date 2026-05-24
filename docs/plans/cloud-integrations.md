# Cloud Integrations — Drive / Dropbox / OneDrive / Box / GitHub / Slack (Phases I1–I8)

Plan for adding 6 external-service integrations to KycAI behind a single
provider abstraction, with OAuth2 user-tier consent, encrypted refresh
tokens, slash-command UX, LLM tools, and per-folder RAG ingest.

Companion to `multi-chain-custody.md` and `group-chats.md`; runs on its own
branch `feat/cloud-integrations` and explicitly defers `models.py` /
alembic-chain edits until the other two tracks stabilize (see §6).

---

## 1. Goal & non-goals

### Goal — V1 scope

Six providers, one abstraction:

| # | Provider   | Class    | Auth path                 | Primary LLM surface                              |
|---|------------|----------|---------------------------|--------------------------------------------------|
| 1 | Google Drive | storage | OAuth2 + device code      | `drive_list / drive_read / drive_search / drive_write` |
| 2 | Dropbox    | storage  | OAuth2 + PKCE (redirect)  | `dropbox_list / read / search / write`           |
| 3 | OneDrive   | storage  | OAuth2 + device code      | `onedrive_list / read / search / write`          |
| 4 | Box        | storage  | OAuth2 (redirect)         | `box_list / read / search / write`               |
| 5 | GitHub     | collab   | OAuth2 + device code      | `github_repo_list / file_read / issue_create / pr_comment` |
| 6 | Slack      | collab   | OAuth2 (redirect)         | `slack_channels / messages_read / message_send / search` |

V1 deliverables:

- `cloud_connections` + `cloud_ingest_subscriptions` schema (one migration).
- Provider-agnostic `CloudIntegration` ABC + `OAuthFlow` state machine.
- 6 provider adapters behind the ABC.
- OAuth callback surface on existing `api/v1` (`/oauth/v1/callback/<provider>`)
  — minimal static landing page, redirects to `t.me/uncensoredkyc_bot?start=oauth_<state>`.
- Device-code flow (pure-Telegram) for Google / OneDrive / GitHub.
- Slash commands: `/connect`, `/disconnect`, `/clouds`, `/ingest add|list|remove`.
- RAG ingest worker reusing Phase 8B `note_chunks` (HNSW + BM25 + RRF).
- Pro+ tier gate (free / max-trial → blocked).
- Fernet-encrypted refresh tokens, reuse existing `token_encryption_key(s)` chain.

### Non-goals (V1, explicit)

- ❌ Service-account / org-wide tenant flows. Per-user OAuth only.
- ❌ Real-time push (Drive change-notifications, Dropbox webhooks, OneDrive
  subscriptions, Slack RTM/Events socket). Polling only in V1; webhooks → V2.
- ❌ Write quotas / per-provider rate-limit smoothing beyond aiohttp 429 retries.
- ❌ Multi-account per provider. One active connection per `(user_tid, provider)`.
- ❌ Sharing flows (Drive `permissions.create`, Dropbox `sharing_create_shared_link`,
  Slack channel invite). Read/write own resources only.
- ❌ Provider-side OAuth app verification process (Google Sensitive Scopes review,
  Slack app-directory submission) — V1 ships in "internal testing" mode with
  manual user allow-listing on the provider side. Production verification → V2.
- ❌ Folder-tree pickers in Telegram. V1 ingest takes a textual path/repo/channel
  identifier; UX picker is a V2 polish item.
- ❌ Anything under custody (`src/kycai/crypto/`) or group-chats data-layer
  (`group_chats` ORM / migration 0042).

---

## 2. Locked decisions (from preflight Q&A 2026-05-11)

1. **Scope V1 = all 6** (Drive + Dropbox + OneDrive + Box + GitHub + Slack).
   Tripwire: if Phase I3 (Drive pathfinder) wall-clock >5 working days,
   drop Slack + Box to V2 and re-plan.
2. **OAuth on behalf of user**. Service-account mode is non-goal.
3. **Tier = Pro+** (same as Nextcloud Phase 12). Free + trial blocked at
   `/connect` with upgrade hint; admins always allowed.
4. **UX = tools + slash + RAG**. RAG ingest is its own phase (I7), not gated
   into I3–I6 launch.
5. **OAuth callback = device-code where supported, single landing page
   otherwise.** Pure "no public web" is impossible for Dropbox/Box/Slack —
   workaround is one static HTML page on `api.kycai.net/oauth/v1/callback/<provider>`
   that immediately deep-links back into Telegram. Documented in §6 risks.
6. **Branch = `feat/cloud-integrations` off `rename/clawbot-to-kycai`**
   (post-rename baseline; rename was deployed but never merged back into
   `master`, so this branch is the de-facto trunk for `src/kycai/` paths).
   Cloud-integrations can only merge into `master` AFTER (a) `rename`
   lands in `master`, and (b) `feat/group-chats` lands in `master` (both
   touch `models.py` and the alembic chain — groups already has migration
   0042). Hard rule, see §6.

---

## 3. Current state inventory

Reusable today (do not re-invent):

- `src/kycai/cloud/nextcloud.py` (696 LOC) — pattern for per-user HTTP client
  with credential isolation. **Will be renamed reference**, not extended;
  new providers live in `src/kycai/integrations/<provider>.py`.
- `src/kycai/cloud/ingestion.py` (320 LOC) — Nextcloud→`note_chunks` ingest
  loop. Will be generalized into `src/kycai/integrations/ingest.py` in I7.
- `src/kycai/cloud/provisioning.py` (207 LOC) — Nextcloud provisioning; **not
  applicable** to OAuth providers (no admin endpoint), kept untouched.
- `src/kycai/crypto/tokens.py` + `token_encryption_key(s)` in `config/settings.py`
  — Fernet primary + rotation list. Refresh tokens use the same chain.
- `src/kycai/tools/registry.py` — tool registration surface (already hosts
  `cloud_*` Nextcloud tools).
- `src/kycai/telegram/bot.py` — Aiogram router registration (+1 line per phase).
- `api/v1` (Phase 11) — already serves HTTPS, blue-green, behind cloudflared
  on gate VPS. Adding `/oauth/v1/callback/<provider>` is a single new router.
- Phase 8B `note_chunks` + HNSW + BM25 + RRF — target index for RAG ingest.
- Phase 24 Pro+ tier gate (`access/tier_gate.py`) — drop-in for I3+.

Not present, must build:

- `src/kycai/integrations/` package (new).
- `cloud_connections`, `cloud_ingest_subscriptions` tables.
- OAuth state-machine in Redis (`oauth:state:<token>` TTL 10 min).
- Per-provider scope manifests + token-refresh policy.
- Static landing-page template for redirect-flow providers.

---

## 4. Schema (Phase I1)

Migration `0043_cloud_integrations.py` — depends on alembic head; **rebase
required if `feat/group-chats` lands 0042 first** (it has). New head = 0043
on this branch, merge-migration handled at integration time.

```sql
CREATE TYPE cloud_provider_enum AS ENUM (
    'gdrive','dropbox','onedrive','box','github','slack'
);

CREATE TABLE cloud_connections (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_tid            BIGINT NOT NULL REFERENCES users(tid) ON DELETE CASCADE,
    provider            cloud_provider_enum NOT NULL,
    account_id          TEXT NOT NULL,             -- provider-native user id
    account_label       TEXT,                      -- email / handle, display only
    refresh_token_enc   BYTEA NOT NULL,            -- Fernet via token_encryption_keys
    access_token_enc    BYTEA,
    access_expires_at   TIMESTAMPTZ,
    scopes              TEXT[] NOT NULL DEFAULT '{}',
    status              TEXT NOT NULL DEFAULT 'active',  -- active|revoked|error
    last_error          TEXT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (user_tid, provider, account_id)
);

CREATE INDEX cloud_connections_active_idx
    ON cloud_connections (user_tid, provider)
    WHERE status = 'active';

CREATE INDEX cloud_connections_refresh_due_idx
    ON cloud_connections (access_expires_at)
    WHERE status = 'active' AND access_expires_at IS NOT NULL;

CREATE TABLE cloud_ingest_subscriptions (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    connection_id       UUID NOT NULL REFERENCES cloud_connections(id) ON DELETE CASCADE,
    user_tid            BIGINT NOT NULL,           -- denormalized for fast user-scope queries
    resource_kind       TEXT NOT NULL,             -- folder|repo|channel|label
    resource_id         TEXT NOT NULL,             -- provider-native resource id
    resource_label      TEXT,                      -- human-readable
    last_synced_at      TIMESTAMPTZ,
    next_sync_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    cursor              TEXT,                      -- delta cursor (pageToken/etag/ts)
    error_count         INT NOT NULL DEFAULT 0,
    last_error          TEXT,
    status              TEXT NOT NULL DEFAULT 'active',  -- active|paused|error
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (connection_id, resource_kind, resource_id)
);

CREATE INDEX cloud_ingest_due_idx
    ON cloud_ingest_subscriptions (next_sync_at)
    WHERE status = 'active';
```

Notes:

- `refresh_token_enc BYTEA` — Fernet ciphertext bytes, not base64-string.
- `access_token_enc` is optional — only cached if provider TTL >5 min, else
  re-derived per-call from refresh_token.
- `cloud_ingest_subscriptions.cursor` is opaque per provider (Drive
  `pageToken`, Dropbox `cursor`, GitHub `since` timestamp, Slack `oldest` ts).
- ORM lives in `src/kycai/db/models.py` — additions ONLY after groups G2
  closes (see §6 branch rule).

---

## 5. Phases

### Phase I1 — Foundation: schema + abstraction + OAuth state machine

**Branch off `rename/clawbot-to-kycai` (not `feat/group-chats`)** to avoid
inheriting WIP. (`master` is pre-rename Clawbot and lacks `src/kycai/`;
the rename branch is the post-rename baseline until rename merges back
into `master`.)

Deliverables:

- Alembic migration `0043_cloud_integrations.py` (schema above).
- `src/kycai/integrations/__init__.py` — package skeleton.
- `src/kycai/integrations/provider_base.py` — `CloudIntegration` ABC:
  ```
  class CloudIntegration(Protocol):
      provider: ClassVar[str]
      kind: ClassVar[Literal['storage','collab']]
      scopes: ClassVar[list[str]]
      async def list_resources(...): ...
      async def read_resource(...): ...
      async def write_resource(...): ...   # storage only; collab raises
      async def search(...): ...
      async def get_usage(...) -> CloudUsage: ...
  ```
- `src/kycai/integrations/oauth.py` — `OAuthFlow`:
  - `start(user_tid, provider, intent) -> (auth_url | device_code_payload, state)`
  - `complete_via_code(code, state)` (web callback path)
  - `complete_via_device(user_tid, provider)` (polling path)
  - State token = `secrets.token_urlsafe(24)`, Redis `oauth:state:{token}` JSON
    `{tid, provider, intent, created_at, code_verifier?}`, TTL 600s.
- `src/kycai/integrations/tokens.py` — wraps Fernet encrypt/decrypt + auto-refresh
  on expiry; reuses `token_encryption_keys` rotation chain from `config/settings.py:457`.
- Unit tests: state-machine happy path, expired state, replay protection,
  Fernet encrypt→decrypt roundtrip.

Out-of-scope here: no real provider, no slash commands, no api-v1 route yet.

**DOD**: `pytest tests/unit/test_integrations_oauth.py` green, migration
applies + rolls back, package importable.

---

### Phase I2 — OAuth callback infrastructure + `/connect` UX skeleton

Deliverables:

- New router `src/kycai/api/v1/oauth_router.py`:
  - `GET /oauth/v1/callback/{provider}?code=...&state=...`
  - Validates state, exchanges code via `OAuthFlow.complete_via_code()`,
    persists `cloud_connections` row.
  - Renders one static HTML page (`templates/oauth_complete.html`): shows
    "✓ Connected as <email> — open Telegram" with a deep-link button
    `tg://resolve?domain=uncensoredkyc_bot&start=oauth_done_<short_token>`.
  - Failure path: same template, red banner + retry hint, no token saved.
- `src/kycai/telegram/cloud_commands.py`:
  - `/connect` → 6-button inline keyboard.
  - On provider pick → `OAuthFlow.start()`:
    - device-code providers (gdrive/onedrive/github): bot replies with code +
      verification URL, polls every 5s up to 5 min.
    - redirect providers (dropbox/box/slack): bot replies with single
      "Authorize <Provider>" button (URL = provider authorize page).
  - `/start oauth_done_<token>` deep-link handler: shows
    "✓ <Provider> connected — try `/clouds`".
  - `/disconnect <provider>`: revokes locally (status='revoked'), best-effort
    provider revoke endpoint, deletes ingest subs.
  - `/clouds`: lists active connections + sub counts per provider.
- Aiogram router registered in `bot.py` (one-line add behind feature flag
  `CLOUD_INTEGRATIONS_ENABLED`, default `false` until I8).
- Pro+ tier gate at `/connect` entry point.
- env additions in `.env.example`:
  ```
  CLOUD_INTEGRATIONS_ENABLED=false
  OAUTH_GDRIVE_CLIENT_ID=
  OAUTH_GDRIVE_CLIENT_SECRET=
  OAUTH_DROPBOX_CLIENT_ID=
  ... (per provider)
  OAUTH_REDIRECT_BASE_URL=https://api.kycai.net/oauth/v1/callback
  ```

**DOD**: end-to-end flow works **with a mock provider** (no real provider
yet); state replay returns 400; deep-link returns user to bot.

---

### Phase I3 — Google Drive (pathfinder)

Tripwire: if this phase >5 working days, drop Slack + Box to V2.

Deliverables:

- `src/kycai/integrations/gdrive.py` — implements `CloudIntegration`:
  - Auth: device-code (`https://oauth2.googleapis.com/device/code`) + polling.
  - Scopes: `drive.readonly` + `drive.file` (write only files we created).
  - Operations: `files.list`, `files.get` (media + meta), `files.create`
    (multipart upload), `files.list?q=fullText contains 'X'`.
  - Pagination: `pageToken`, page size 100.
  - Retry: 429 with `Retry-After`, 5xx with exponential backoff, max 3 attempts.
- LLM tools registered in `src/kycai/tools/cloud_integrations.py`:
  - `drive_list(folder_path: str | None) -> list[CloudFile]`
  - `drive_read(file_id: str) -> CloudReadResult` (text content + meta;
    binary → returns metadata + offers `file_delivery` handoff)
  - `drive_search(query: str, limit: int = 20)`
  - `drive_write(folder_id: str, filename: str, content: str | bytes)`
- Tool descriptors added to `src/kycai/agents/system_prompts.py`
  (single conservative edit — read+merge, don't rewrite the prompt).
- Unit tests against `httpx.MockTransport` recording of real Drive responses.
- One integration test (skipped unless `GDRIVE_TEST_REFRESH_TOKEN` env set)
  hits a real sandbox Drive account.

**DOD**: admin (you) connects own Drive, `drive_list("/")` works in bot,
`drive_read` returns text of a test doc, write creates a file in user's
"KycAI" folder.

---

### Phase I4 — Dropbox + OneDrive + Box (storage providers in parallel)

Once I3 cements the abstraction, these are template instantiations and can
be implemented in parallel (3 sub-agents acceptable here, since file
boundaries are clean: one provider file each).

Deliverables (per provider):

- `src/kycai/integrations/<provider>.py`.
- Tools: `<provider>_list / read / search / write`.
- Provider-specific notes:
  - **Dropbox**: PKCE flow (no device code). `/files/list_folder` + `/files/download`
    (HTTP header `Dropbox-API-Arg` for params), `/files/upload`, `/files/search_v2`.
  - **OneDrive**: device code via Microsoft identity platform. Graph API
    `/me/drive/root:/path:/children`, `/me/drive/items/{id}/content`,
    `/me/drive/root/search(q='X')`. Scope: `Files.ReadWrite` + `offline_access`.
  - **Box**: redirect-only OAuth, JWT app config required for production
    (V1 uses standard OAuth, JWT → V2). API v2.0: `/folders/{id}/items`,
    `/files/{id}/content`, `/search`.
- Each ships with its httpx recording fixture set.

**DOD**: admin connects all 3, list/read on a known test file works in
each.

---

### Phase I5 — GitHub (collab class)

Different shape than storage — repos, files, issues, PRs.

Deliverables:

- `src/kycai/integrations/github.py`:
  - Auth: device flow (`https://github.com/login/device/code`).
  - Scopes: `repo` (read+write) for V1; fine-grained PAT scopes → V2.
  - `write_resource` raises `NotImplementedError("github uses specialized tools")`.
- Specialized LLM tools (NOT generic storage tools):
  - `github_repo_list() -> list[Repo]`
  - `github_file_read(repo: str, path: str, ref: str = 'HEAD')`
  - `github_file_write(repo: str, path: str, content: str, branch: str, message: str)`
    — creates branch + commit + opens PR; never pushes to default branch directly.
  - `github_issue_create(repo: str, title: str, body: str, labels: list[str])`
  - `github_pr_list(repo: str, state: str = 'open')`
  - `github_pr_comment(repo: str, pr_number: int, body: str)`
- Hard guard: `github_file_write` MUST go through PR; direct-to-default-branch
  is forbidden in V1 (refuses with explanation).

**DOD**: admin connects own GitHub, lists repos, reads a file from a
private repo, creates a test issue.

---

### Phase I6 — Slack (collab class)

Deliverables:

- `src/kycai/integrations/slack.py`:
  - Auth: OAuth v2 (redirect-only, no device code).
  - Scopes: `channels:read`, `channels:history`, `groups:read`, `groups:history`,
    `chat:write`, `search:read`, `users:read`.
  - V1 = user-token install (`xoxp-`), not bot-token; bot install → V2.
- Tools:
  - `slack_channels_list() -> list[Channel]`
  - `slack_messages_read(channel: str, limit: int = 50, before_ts: str | None)`
  - `slack_message_send(channel: str, text: str, thread_ts: str | None)`
    — note: `as_user` is deprecated; sends as the authorizing user.
  - `slack_search(query: str, count: int = 20)`
- Confirmation gate on `slack_message_send`: if `extra_system` indicates
  external-effect-sensitive context, require explicit user confirm before
  posting (defensive — Slack messages are visible to others).

**DOD**: admin connects own Slack workspace, lists channels, reads recent
messages from a test channel, sends a test message.

---

### Phase I7 — RAG ingest (cross-provider)

Generalization of `src/kycai/cloud/ingestion.py` into provider-pluggable
worker. Reuses Phase 8B `note_chunks` table + HNSW + BM25 + RRF.

Deliverables:

- `src/kycai/integrations/ingest.py`:
  - Background loop (asyncio task launched from `main.py`, behind feature
    flag `CLOUD_INGEST_ENABLED`).
  - Picks `cloud_ingest_subscriptions WHERE next_sync_at <= NOW() AND status='active'`
    in batches of 10, with `SKIP LOCKED`.
  - Per-provider delta strategy:
    - Drive: `changes.list?pageToken=<cursor>`.
    - Dropbox: `/files/list_folder/continue?cursor=<cursor>`.
    - OneDrive: `/drive/root/delta?token=<cursor>`.
    - Box: polling (delta API is enterprise-tier; V1 uses
      `modified_at > last_synced_at`).
    - GitHub: `repos/<repo>/commits?since=<ts>` + file tree diff.
    - Slack: `conversations.history?oldest=<ts>` per channel.
  - Each new/changed item → `note_chunks` upsert with `source_kind='cloud'`,
    `source_provider=<provider>`, `source_resource_id=<id>`.
  - Schedule: linear backoff 5m → 15m → 1h → 6h based on `error_count`;
    success resets to base interval (default 30m, configurable per sub).
- `/ingest add <provider> <path-or-id>` — slash command + tier gate.
- `/ingest list` — shows subs grouped by provider with last-sync-age.
- `/ingest remove <id>` — soft-delete sub + clean note_chunks where
  `source_provider+source_resource_id` match.
- Search side: existing `note_search` tool extended to filter by
  `source_provider` (optional arg).

**DOD**: a subscribed Drive folder ingests 10 test docs, `note_search`
returns them with provider attribution, removing the sub clears them.

---

### Phase I8 — Closure: production rollout + monitoring

Deliverables:

- Prometheus metrics:
  - `cloud_oauth_state_active{provider}` gauge.
  - `cloud_token_refresh_total{provider,outcome}` counter.
  - `cloud_api_calls_total{provider,operation,outcome}` counter.
  - `cloud_api_latency_seconds{provider,operation}` histogram.
  - `cloud_ingest_lag_seconds{provider}` gauge.
- Grafana dashboard (one new dashboard, UID `cloud-integrations`).
- 2 alerts:
  - `CloudIngestStalled` — no successful sync in 24h for any active sub.
  - `CloudTokenRefreshFailing` — >5% refresh failures over 30m per provider.
- Admin commands:
  - `/admin clouds stats` — per-provider connection + sub counts + error rate.
  - `/admin clouds revoke <user_tid> <provider>` — admin-side disconnect.
- Documentation:
  - `docs/ops/cloud-integrations.md` — runbook for token-expiry storms,
    provider rate-limit incidents, OAuth-app key rotation.
  - User-facing `docs/user/cloud-integrations.md` — how to connect each provider.
- Flip `CLOUD_INTEGRATIONS_ENABLED=true` on green first, soak 48h,
  then blue.
- Tag `cloud-integrations-v1` on the merge commit.

**DOD**: green soaks 48h with admin-only test users, metrics report sane
values, no auth-related alerts firing, then production flip.

---

## 6. Risks & explicit non-protections

### Risks (mitigation in plan)

1. **"Pure Telegram-only OAuth" not possible for Dropbox / Box / Slack.**
   Mitigation: single static landing page on `api.kycai.net/oauth/v1/callback/<provider>`
   that immediately deep-links to bot. Documented in §2 decision #5.
   User experience: "click Authorize → browser → click 'Open Telegram'" —
   one extra hop vs pure device-code path.

2. **OAuth-app verification lead times.**
   - Google Sensitive Scopes review: 4-6 weeks for production approval.
     V1 mitigation: stay in "testing" mode, allow-list up to 100 test users
     on Google Cloud Console.
   - Slack App Directory: not required for private workspaces but is for
     public install — V1 stays private (workspace-install only).
   - Dropbox / Box / OneDrive / GitHub: no production review required for
     standard scopes.
   **Action**: register OAuth apps on day 1 of I2 (long-lead-time item).

3. **Branch contention with `feat/group-chats` and `feat/multi-chain-custody`.**
   Both touch `src/kycai/db/models.py` and the alembic chain.
   Mitigation:
   - `feat/cloud-integrations` branches off `rename/clawbot-to-kycai`
     (not off either WIP branch and not off `master`, which is pre-rename).
   - **HARD RULE**: no edits to `models.py` until `feat/group-chats` G2
     closes and merges. Track in §6 of group-chats plan.
   - Alembic head will collide if groups lands 0042 before we merge — plan
     for a merge migration at integration time.
   - File-ownership matrix in §7 enforced via PR checklist.

4. **Token-refresh storm at scale.**
   At 100 connected users × 6 providers = 600 refresh tokens. Most providers
   ship 1h access-token TTL → 600 refreshes/hour worst case.
   Mitigation: lazy refresh (only on use), `access_expires_at` indexed,
   refresh batched in the same loop as ingest sync (I7), backoff on 429.

5. **Tripwire on I3 wall-clock.** If Drive pathfinder takes >5 working days,
   the "all 6 in V1" scope is too optimistic — drop Slack + Box to V2 and
   re-baseline.

### Explicit non-protections

- ❌ We do NOT protect against the user revoking access on the provider
  side. Detection is reactive: next API call returns 401 → set
  `cloud_connections.status='error'`, send DM, stop ingest.
- ❌ We do NOT protect against provider-side mass token invalidation
  (e.g., Google security audit revoking app). Bulk re-consent flow → V2.
- ❌ We do NOT cache provider data outside RAG ingest. List/read calls are
  always live → user sees current state at the cost of latency.
- ❌ We do NOT preserve file permissions or sharing state across providers.
  RAG ingest stores text only.

---

## 7. File ownership matrix

### Owned by this branch (exclusive write)

```
src/kycai/integrations/__init__.py
src/kycai/integrations/provider_base.py
src/kycai/integrations/oauth.py
src/kycai/integrations/tokens.py
src/kycai/integrations/gdrive.py
src/kycai/integrations/dropbox.py
src/kycai/integrations/onedrive.py
src/kycai/integrations/box.py
src/kycai/integrations/github.py
src/kycai/integrations/slack.py
src/kycai/integrations/ingest.py
src/kycai/api/v1/oauth_router.py
src/kycai/api/v1/templates/oauth_complete.html
src/kycai/tools/cloud_integrations.py
src/kycai/telegram/cloud_commands.py
src/kycai/db/alembic/versions/0043_cloud_integrations.py
tests/unit/test_integrations_*.py
docs/plans/cloud-integrations.md
docs/ops/cloud-integrations.md
docs/user/cloud-integrations.md
```

### Shared (coordinate — never touch concurrently with groups/custody)

```
src/kycai/db/models.py            ← LATE-merge after groups G2 close
src/kycai/agents/system_prompts.py ← read+merge only; one PR per provider
src/kycai/telegram/bot.py         ← one-line router registration per phase
src/kycai/config/settings.py      ← OAUTH_* env additions in I2 only
src/kycai/api/v1/router.py        ← include oauth_router in I2 only
.env.example                      ← OAUTH_* additions in I2 only
```

### Must NOT touch

```
src/kycai/crypto/                 ← custody track
src/kycai/db/alembic/versions/0042_group_chats.py  ← groups track
src/kycai/telegram/group_*.py     ← groups track
docs/plans/multi-chain-custody.md
docs/plans/group-chats.md
```

---

## 8. Closure (filled in as phases land)

- [x] I1 — Foundation (commit `65c4bbc`)
- [x] I2 — OAuth callback + `/connect` UX (commit `7cad796`)
- [x] I3 — Google Drive pathfinder (commit `c4d4694`)
- [x] I4 — Dropbox + OneDrive + Box (commit `9c5d1bd`-ish)
- [x] I5 — GitHub (commit `828f2cd`)
- [x] I6 — Slack (commit `5fd3303`)
- [x] I7 — RAG ingest (commit `7266ea9`)
- [x] I8 — Closure: prod rollout + monitoring (this commit)

**Total**: 8 phases, all code shipped on `feat/cloud-integrations`,
behind `CLOUD_INTEGRATIONS_ENABLED=false`.  Live verification gated
on §9 owner-side OAuth app registrations.

Closure tag: `cloud-integrations-v1` on merge commit into `master`.

Rollback: revert merge commit; set `CLOUD_INTEGRATIONS_ENABLED=false` +
`CLOUD_INGEST_ENABLED=false`; migration 0043 has explicit `downgrade()`
that drops both tables + enum.

---

## 9. Out-of-band tasks for owner (you, not Claude)

These can't be scripted from the bot; do them in parallel with I1–I2:

1. **Register OAuth apps** (long-lead-time, day 1 of plan):
   - [ ] Google Cloud Console → OAuth 2.0 Client ID (TV/Limited Input device).
         Add test users (admin Telegram-linked Google accounts).
   - [ ] Dropbox App Console → Scoped app, type "App folder", PKCE.
   - [ ] Microsoft Entra (Azure AD) → App registration, public client +
         device code flow, scopes `Files.ReadWrite offline_access`.
   - [ ] Box Developer Console → Custom App, Standard OAuth 2.0.
   - [ ] GitHub Developer settings → OAuth App, enable device flow.
   - [ ] Slack api.slack.com → New App, OAuth & Permissions scopes per §5.
2. **Set redirect URI** on Dropbox/Box/Slack apps to
   `https://api.kycai.net/oauth/v1/callback/<provider>`.
3. **Confirm `api.kycai.net` cloudflared route** still healthy on gate VPS
   (referenced in memory as Phase 11.5 closure 2026-04-22; verify before I2).
4. **Decide on test Google account** for Drive integration testing (not
   your personal email — create a dedicated `kycai-test@gmail.com`).
5. **Provider rate-limit quota requests** (if launching to >50 users):
   - Google Drive: default 1000 QPS, usually fine.
   - Dropbox: 1200 req/min/user, fine.
   - OneDrive: 10k req/min/app, fine.
   - Box: 1000 req/min, fine.
   - GitHub: 5000 req/hour authenticated, can be tight with ingest — monitor.
   - Slack: tier-2 methods 20/min/workspace, ingest design must respect.
