# Python SDK for KUSai API

Auto-generated client for the `/api/v1/*` public surface, produced by
[openapi-python-client](https://github.com/openapi-generators/openapi-python-client).

## Layout

```
sdk/python/
  kusai-python/          ← the SDK package
    kusai/
      __init__.py        (thin wrapper exporting Client + AuthenticatedClient)
      client.py          (httpx-backed clients)
      api/               (auto-generated endpoint modules, grouped by tag)
        vault_notes/
        vault_search/
        vault_folders/
        vault_links/
        vault_revisions/
        vault_me/
      models/            (~49 Pydantic-ish models derived from response schemas)
      errors.py
      types.py
    README.md
    pyproject.toml
    setup.py
  PUBLISHING.md          ← manual publish steps
  regen.sh               ← regeneration script (rerun whenever /api/v1 schema changes)
```

## Regenerating

```
bash sdk/python/regen.sh
```

The script dumps the current FastAPI OpenAPI schema, filters to
`/api/v1`, and regenerates `sdk/python/kusai-python/` in place. Two
post-processing fixups are applied after generation:

1. `from __future__ import annotations` prepended to every `.py` file
   to work around the generator omitting it (Python ≥3.12 needs it
   for forward references inside class bodies).
2. `except TypeError, ValueError, ...` (Python-2 exception syntax
   emitted by openapi-python-client 0.28.3) rewritten to
   `except (TypeError, ValueError, ...):`.

Both are idempotent; re-running the script on a clean tree leaves the
SDK unchanged.

## Publishing

The SDK is NOT auto-published. See `sdk/python/PUBLISHING.md` for the
manual flow an operator runs when ready to upload a new release to
PyPI or a private index.

## Out-of-scope for this SDK

* No retry / circuit-breaker policies (callers wire their own).
* No caching layer (stateless client — rely on server-side rate
  limits).
* No streaming support beyond what httpx provides natively.

These can be added in Phase 12 via a thin hand-written wrapper if the
auto-generated ergonomics turn out to be rough in real use.
