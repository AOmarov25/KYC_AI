# kusai-python

Official Python SDK for the [KUSai API](https://kusai.ai). Auto-generated from the
`/api/v1` OpenAPI spec.

## Install

```bash
pip install kusai-python
```

## Quick start

### 1. Create an API key

Create one using your KUSai account: `POST /api/v1/api-keys` with a JWT that
carries `vault:admin` scope. The response body includes the full `ck_live_...`
secret exactly **once** — save it somewhere durable.

### 2. List your notes

```python
from kusai import AuthenticatedClient
from kusai.api.vault_notes import list_notes_api_v1_notes_get as list_notes

client = AuthenticatedClient(
    base_url="https://api.kusai.ai",
    token="ck_live_...",
)

with client as c:
    notes = list_notes.sync(client=c)
    for note in notes.notes:
        print(f"{note.id}  {note.title}  (rev {note.revision})")
```

### 3. Create a note

```python
from kusai.api.vault_notes import create_note_api_v1_notes_post as create_note
from kusai.models import NoteCreate

payload = NoteCreate(
    title="My first API note",
    body="# Hello\n\nCreated via the SDK.",
    tags=["demo"],
)
note = create_note.sync(client=c, body=payload)
print(f"Created note id={note.id}")
```

### 4. Search

```python
from kusai.api.vault_search import search_api_v1_search_get as search

results = search.sync(client=c, q="hello", top_k=5)
for hit in results.results:
    print(f"{hit.score:.2f}  {hit.title}  — {hit.snippet}")
```

## Authentication modes

The SDK accepts any bearer token in `AuthenticatedClient(token=...)`. Two
formats are supported by the server:

| Format | Auth path | Use case |
|---|---|---|
| `ck_live_{32 chars}` | DB-backed API key | Long-lived programmatic access |
| `<JWT>` (HS256) | Sync JWT validator | Short-lived session tokens |

For new applications, prefer API keys — they can be revoked individually via
`DELETE /api/v1/api-keys/{id}` without invalidating other clients.

## Rate limits

Every call is subject to a per-tier vault_api rate limit (separate from any
per-account chat quota). On exhaustion the server returns HTTP 429 with a
`Retry-After` header and the error envelope:

```json
{
  "error": {
    "code": "rate_limit_exceeded",
    "limit_type": "rpm",
    "limit": 60,
    "retry_after_seconds": 47
  }
}
```

The SDK surfaces this as a `UnexpectedStatus` from `kusai.errors` — catch it
and honour the `Retry-After` header via `response.headers["retry-after"]`.

## Error envelope

Every 4xx/5xx response follows the same shape:

```json
{"error": {"code": "...", "message": "...", ...extras}}
```

Concrete error codes you might see:

| Status | Code | Meaning |
|---|---|---|
| 401 | `invalid_api_key` / `missing bearer token` | Auth failure |
| 401 | `api_key_expired` | Key past its `expires_at` |
| 403 | `insufficient_scope` | Key lacks the required scope |
| 404 | `note_not_found` | Target note does not exist or belongs to another user |
| 402 | `quota_exceeded` | Tier vault quota (max_notes / size / note_ops_per_day) hit |
| 409 | `version_conflict` | Optimistic-lock mismatch on update |
| 429 | `rate_limit_exceeded` | rpm/rpd/tpd/burst tripped |

## Sync vs async

Every endpoint module exposes four callables. Use whichever fits:

```python
# Blocking, returns parsed body (or None on 4xx if auto-raise is disabled):
data = list_notes.sync(client=c)

# Blocking, returns the full Response[T] with status + headers:
resp = list_notes.sync_detailed(client=c)

# Async analogues:
data = await list_notes.asyncio(client=c)
resp = await list_notes.asyncio_detailed(client=c)
```

## Available endpoints (v0.1.0)

22 operations across 6 groups:

* `kusai.api.vault_notes` — list, create, get, update, append, delete
* `kusai.api.vault_search` — hybrid search
* `kusai.api.vault_folders` — list folders, move note
* `kusai.api.vault_links` — backlinks, outgoing, broken
* `kusai.api.vault_revisions` — list, get, rollback
* `kusai.api.vault_me` — me, usage, health, api-keys CRUD

Run `python -c "from kusai.api import <group>; help(<group>)"` to enumerate
operations programmatically.

## Regenerating

This SDK is auto-generated. To refresh from the latest `/api/v1` spec:

```bash
bash /opt/kyc/sdk/python/regen.sh
```

See `../README.md` for details on the post-generation fixups (future-import
injection + Python-2 `except` syntax rewrite).

## Status

* **v0.1.0** — first public surface, paired with the server release that
  shipped Phase 11 (vault public API).
* Ergonomics are intentionally thin. A hand-written wrapper is planned for
  Phase 12 once real usage exposes the rough edges.
