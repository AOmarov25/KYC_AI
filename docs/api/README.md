# KUSai Public API

The `/api/v1/*` surface is the public HTTP API. This directory holds
developer-facing docs for external integrators.

## Index

* [getting-started.md](getting-started.md) — authentication, first
  request, rate limits, error handling, pagination, common
  workflows.

## Interactive references

* **Swagger UI** — `GET /docs`
  [http://localhost:8000/docs](http://localhost:8000/docs) when the
  server is running. Try operations live with your bearer token.
* **Redoc** — `GET /redoc`
  [http://localhost:8000/redoc](http://localhost:8000/redoc) —
  clean, read-optimised rendering of the same OpenAPI spec.
* **Raw OpenAPI JSON** — `GET /openapi.json`
  Useful if you want to regenerate the SDK or drive a different
  code generator.

## SDK

A Python SDK is auto-generated from the same OpenAPI spec. See
[sdk/python/README.md](../../sdk/python/README.md) and
[sdk/python/kusai-python/README.md](../../sdk/python/kusai-python/README.md)
for installation, usage, and regeneration notes.

## Status

KUSai Public API ships as part of Phase 11 (see
[logs/phase-11-complete.md](../../logs/phase-11-complete.md) for the
full closure trail). The `/api/v1` surface is code-complete and
covered by integration tests, but the deployment plumbing ("which
container actually runs uvicorn for the public API") is tracked as
Phase 11.5 — see
[logs/phase-11B-preflight-diagnosis.md](../../logs/phase-11B-preflight-diagnosis.md)
for the diagnosis. Do NOT announce the API externally until 11.5
lands.

## Support

File an issue in the internal tracker for:
* Bugs in the API behaviour (unexpected 5xx, wrong response shape).
* Missing endpoints or fields you need.
* Rate limits that don't match your use case.

For SDK-specific issues (packaging, ergonomics), see the
[KUSai Python SDK](https://pypi.org/project/kusai-python/) — once
published per the PUBLISHING.md manual flow.
