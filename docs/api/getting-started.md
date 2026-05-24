# KUSai API — Getting Started

## Base URL

```
https://api.kusai.ai          # production (Phase 11.5 when deployed)
http://localhost:8000         # local development
```

Every endpoint below lives under `/api/v1`. Swagger UI at `/docs`
renders the full reference interactively.

## 1. Authentication

KUSai accepts two bearer-token formats:

| Format | Source | Lifetime | Best for |
|---|---|---|---|
| `ck_live_{32 chars}` | `POST /api/v1/api-keys` | Revocable (no hard expiry unless set) | Server-to-server integrations |
| `<JWT>` (HS256) | Your KUSai account session | Short (10 min default) | Browser / SDK flows |

### Creating your first API key

You need a JWT with `vault:admin` scope to mint API keys. Exchange
your account credentials for a JWT first, then:

```bash
curl -X POST https://api.kusai.ai/api/v1/api-keys \
  -H "Authorization: Bearer <JWT with vault:admin>" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "local-dev",
    "scopes": ["vault:read", "vault:write"]
  }'
```

The response body carries the full key **once**:

```json
{
  "id": "3f7d...",
  "key": "ck_live_abcd1234EFgh5678ijklMNopqrst9012",
  "name": "local-dev",
  "key_prefix": "ck_live_abcd",
  "scopes": ["vault:read", "vault:write"],
  "created_at": "2026-04-22T19:30:00+00:00",
  "expires_at": null,
  "warning": "Store this key securely. It will not be shown again."
}
```

Save `key` somewhere durable (password manager, CI secret store). You
cannot retrieve it again — if lost, revoke via
`DELETE /api/v1/api-keys/{id}` and create a new one.

## 2. Make your first request

### curl

```bash
curl https://api.kusai.ai/api/v1/me \
  -H "Authorization: Bearer ck_live_abcd1234..."
```

Expected `200 OK` response:

```json
{
  "user_id": "...",
  "telegram_id": 42,
  "plan": "pro",
  "auth_method": "api_key",
  "vault_api_limits": {
    "rpm": 600,
    "rpm_burst": 60,
    "rpd": 20000,
    "tpd": 2000000
  }
}
```

### Python SDK

```python
from kusai import AuthenticatedClient
from kusai.api.vault_me import get_me_api_v1_me_get

client = AuthenticatedClient(
    base_url="https://api.kusai.ai",
    token="ck_live_abcd1234...",
)

with client as c:
    me = get_me_api_v1_me_get.sync(client=c)
    print(f"user_id={me.user_id}  plan={me.plan}")
```

## 3. Rate limits

Every tier has a `vault_api` quota that's separate from any per-account
chat limits:

| Tier       | rpm   | rpm_burst (10s) | rpd     | tpd        |
|------------|------:|----------------:|--------:|-----------:|
| free       | 60    | 10              | 1 000   | 100 000    |
| pro        | 600   | 60              | 20 000  | 2 000 000  |
| zeroclaw   | 6 000 | 300             | 200 000 | 20 000 000 |
| enterprise | ∞     | ∞               | ∞       | ∞          |

* `rpm` = requests per minute (fixed window).
* `rpm_burst` = sliding 10-second cap. Triggers before `rpm` on
  thundering-herd patterns.
* `rpd` = requests per day (fixed window).
* `tpd` = LLM tokens per day; only consumed by RAG-powered endpoints
  (`/api/v1/search`).

When exhausted the server returns:

```
HTTP/1.1 429 Too Many Requests
Retry-After: 47
X-RateLimit-Type: rpm
X-RateLimit-Limit: 60
Content-Type: application/json

{"error": {"code": "rate_limit_exceeded", "limit_type": "rpm",
           "limit": 60, "retry_after_seconds": 47}}
```

Honour `Retry-After` rather than polling. The SDK surfaces the
headers on `sync_detailed` / `asyncio_detailed` responses.

## 4. Error handling

Every 4xx/5xx response uses the same envelope:

```json
{"error": {"code": "...", "message": "...", ...extras}}
```

Common codes:

| Status | Code                      | Cause                                                |
|-------:|---------------------------|------------------------------------------------------|
| 401    | `missing bearer token`    | No `Authorization` header                            |
| 401    | `invalid_api_key`         | Key not found, revoked, or malformed                 |
| 401    | `api_key_expired`         | Key past its `expires_at`                            |
| 403    | `insufficient_scope`      | Valid auth but scope doesn't cover the op            |
| 404    | `note_not_found`          | Note doesn't exist OR belongs to another user        |
| 402    | `quota_exceeded`          | Tier vault quota hit (`max_notes`, size, ops/day)   |
| 409    | `version_conflict`        | Optimistic-lock mismatch on PATCH                    |
| 422    | (FastAPI validation)      | Request body doesn't match the schema                |
| 429    | `rate_limit_exceeded`     | See §3                                               |

Note: cross-user access returns **404**, not 403. This is by design —
we don't confirm the existence of another user's resources.

## 5. Pagination

`GET /api/v1/notes` uses offset pagination today:

```
GET /api/v1/notes?page=1&page_size=20
```

Response:

```json
{
  "notes": [ ... ],
  "page": 1,
  "page_size": 20,
  "total": 143
}
```

`page` starts at 1. `page_size` clamps to [1, 100] server-side.

Other listing endpoints (`/folders`, `/links/broken`, `/notes/{id}/
revisions`) return all matching rows up to a per-endpoint cap
(e.g. `limit` query param on `/links/broken` and `/revisions`).

Cursor pagination is on the Phase 12 roadmap once offset performance
becomes a bottleneck.

## 6. Common workflows

### Create → read → update → append → delete

```python
from kusai import AuthenticatedClient
from kusai.api.vault_notes import (
    create_note_api_v1_notes_post as create_note,
    get_note_api_v1_notes_identifier_get as get_note,
    update_note_api_v1_notes_identifier_patch as update_note,
    append_note_api_v1_notes_identifier_append_post as append_note,
    delete_note_api_v1_notes_identifier_delete as delete_note,
)
from kusai.models import NoteCreate, NoteUpdate, NoteAppend

c = AuthenticatedClient(base_url="https://api.kusai.ai", token="ck_live_...")

with c as client:
    # create
    created = create_note.sync(
        client=client,
        body=NoteCreate(title="Daily log", body="# Monday\n", tags=["work"]),
    )
    note_id = str(created.id)

    # read
    fetched = get_note.sync(client=client, identifier=note_id)
    assert fetched.title == "Daily log"

    # update — send expected_revision for optimistic locking
    updated = update_note.sync(
        client=client,
        identifier=note_id,
        body=NoteUpdate(body="# Monday\n\nFirst line\n", expected_revision=1),
    )

    # append — also optimistic
    appended = append_note.sync(
        client=client,
        identifier=note_id,
        body=NoteAppend(text="Second line", expected_revision=updated.revision),
    )

    # delete — soft delete; note becomes invisible to all subsequent reads
    delete_note.sync(client=client, identifier=note_id)
```

### Search

```python
from kusai.api.vault_search import search_api_v1_search_get as search

results = search.sync(client=client, q="monday planning", top_k=5)
for r in results.results:
    print(f"{r.score:.2f} | {r.title} | {r.snippet[:80]}")
```

### Rollback

```python
from kusai.api.vault_revisions import (
    list_revisions_api_v1_notes_identifier_revisions_get as list_revs,
    rollback_revision_api_v1_notes_identifier_rollback_revision_num_post as rollback,
)

# See all revisions
history = list_revs.sync(client=client, identifier=note_id)
for r in history.revisions:
    print(f"rev {r.revision_num}  size={r.size_bytes}  at {r.created_at}")

# Roll back to rev 3; a new revision is created capturing the pre-rollback state
new_rev = rollback.sync(client=client, identifier=note_id, revision_num=3)
print(f"rolled back from rev 3; current revision is now {new_rev.new_current_revision}")
```

## 7. Pro tips

* `POST /api/v1/notes/{id}/move` with `"folder": null` returns the note
  to the inbox.
* `GET /api/v1/links/broken?limit=50` is great for bulk-editing
  wikilink debt after a title-renaming pass.
* `GET /api/v1/me/usage` doesn't consume rate-limit budget — safe to
  poll every 30s for a UI quota meter.
* Health check: `GET /api/v1/health` is public (no auth); suitable
  for a downstream load balancer or uptime monitor.

## 8. Upgrade path

Outgrowing the free tier?

1. Upgrade your account to pro (or higher) via the billing flow.
2. Your existing `ck_live_` keys automatically gain the new tier's
   limits — no need to re-issue. Plan lookup happens at auth time.
3. Check `GET /api/v1/me.plan` to confirm the upgrade landed.

## 9. Getting help

* Bugs / feature requests → internal issue tracker (link in the
  onboarding packet).
* SDK questions → see the SDK README at
  [sdk/python/kusai-python/README.md](../../sdk/python/kusai-python/README.md).
* Design questions about vault semantics (folders, wikilinks,
  revisions) → the Phase 8 / 10 architecture docs under
  [docs/architecture/](../architecture/).
