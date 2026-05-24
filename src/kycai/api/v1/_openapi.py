"""OpenAPI polish for the /api/v1 surface (Phase 11B Commit 12).

FastAPI's auto-generated spec is close enough out of the box, but a
couple of cross-cutting tweaks make the Swagger UI experience
significantly better for API consumers:

1. **Bearer security scheme** — advertise the ``Authorization: Bearer
   ...`` requirement so Swagger UI renders an "Authorize" button and
   the generated Python SDK (Phase 11C) knows to treat the auth
   parameter as a credential, not a plain header.

2. **Error envelope model** — Phase 11A and 11B use a consistent
   ``{"error": {"code": "...", "message": "..."}}`` envelope on all
   4xx/5xx responses. Declaring it as a first-class component so the
   SDK can generate a single ``ApiError`` class instead of re-deriving
   it per endpoint.

3. **Tag group descriptions** — each router declares a ``tags=[]``
   value; we annotate them here so the Swagger UI sidebar shows
   meaningful category headers.

These are all additive: no route signature changes, no response body
changes. The function runs once from ``create_app`` after routers
mount and patches the cached OpenAPI schema.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI


_SECURITY_SCHEME_NAME = "BearerAuth"


# Reusable schema descriptor for the Phase 11A/B error envelope. Not a
# Pydantic model — declaring it as a raw JSON schema avoids round-trip
# surprises with the way FastAPI collects $defs and keeps the envelope
# shape identical to what the exception handlers actually emit.
_ERROR_ENVELOPE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "error": {
            "type": "object",
            "properties": {
                "code": {
                    "type": "string",
                    "description": "Machine-readable error code.",
                    "example": "invalid_api_key",
                },
                "message": {
                    "type": "string",
                    "description": "Human-readable summary.",
                },
            },
            "required": ["code", "message"],
            "additionalProperties": True,
        }
    },
    "required": ["error"],
    "title": "ApiError",
}


_TAG_DESCRIPTIONS: dict[str, str] = {
    "vault-notes": "Note CRUD: create, read, update, append, delete.",
    "vault-search": "Hybrid search (semantic + lexical) across the user's vault.",
    "vault-folders": "Folder enumeration and note-move operations.",
    "vault-links": "Wikilinks graph: backlinks, outgoing, and broken-link index.",
    "vault-revisions": "Revision history and rollback.",
    "vault-me": "User info, usage snapshot, liveness probe, API-key management.",
}


def customise_openapi(app: FastAPI) -> None:
    """Patch *app*'s OpenAPI generator with bearer auth + error schemas.

    Idempotent — safe to call after routers mount. Preserves the
    default schema generation for non-v1 routes.
    """
    original_openapi = app.openapi

    def _generate() -> dict[str, Any]:
        # FastAPI caches the schema at app.openapi_schema; clear on
        # first call so we can inject, then let it cache.
        if app.openapi_schema:
            return app.openapi_schema

        schema = original_openapi()

        # API description
        info = schema.setdefault("info", {})
        info.setdefault(
            "description",
            (
                "KUSai Public API (v1) — vault CRUD, hybrid search, "
                "wikilinks, revisions, and API-key management. "
                "Authentication via Bearer tokens: a long-lived "
                "``ck_live_...`` API key (preferred) or a short-lived "
                "JWT. See /api/v1/health for liveness."
            ),
        )

        # Security scheme
        components = schema.setdefault("components", {})
        security_schemes = components.setdefault("securitySchemes", {})
        security_schemes.setdefault(
            _SECURITY_SCHEME_NAME,
            {
                "type": "http",
                "scheme": "bearer",
                "bearerFormat": "ck_live_* or JWT",
                "description": (
                    "Either a ``ck_live_``-prefixed API key "
                    "(Phase 11A) or an HS256 JWT with vault:read / "
                    "vault:write / vault:admin scopes."
                ),
            },
        )

        # Error envelope schema
        schemas = components.setdefault("schemas", {})
        schemas.setdefault("ApiError", _ERROR_ENVELOPE_SCHEMA)

        # Apply the security requirement to every /api/v1 path operation
        # except /api/v1/health (which is unauthenticated). This does
        # NOT change behaviour — the handlers themselves decide — but
        # it teaches Swagger/SDK generators to attach the bearer.
        for path, ops in schema.get("paths", {}).items():
            if not path.startswith("/api/v1"):
                continue
            for method, op in ops.items():
                if method not in {
                    "get", "post", "put", "patch", "delete", "options"
                }:
                    continue
                if path == "/api/v1/health":
                    continue
                op.setdefault("security", [{_SECURITY_SCHEME_NAME: []}])
                # Attach the error envelope to common 4xx responses that
                # don't already declare a schema. We don't clobber
                # existing entries.
                responses = op.setdefault("responses", {})
                for code in ("401", "403", "404", "429"):
                    if code in responses:
                        continue
                    responses[code] = {
                        "description": {
                            "401": "Unauthenticated — missing / invalid bearer.",
                            "403": "Insufficient scope for the requested operation.",
                            "404": "Not found, or belongs to another user.",
                            "429": "Rate limit exceeded (vault_api tier).",
                        }[code],
                        "content": {
                            "application/json": {
                                "schema": {"$ref": "#/components/schemas/ApiError"},
                            }
                        },
                    }

        # Tag descriptions
        existing_tags = {t.get("name"): t for t in schema.get("tags", [])}
        for name, description in _TAG_DESCRIPTIONS.items():
            if name in existing_tags:
                existing_tags[name].setdefault("description", description)
            else:
                schema.setdefault("tags", []).append(
                    {"name": name, "description": description}
                )

        app.openapi_schema = schema
        return schema

    app.openapi = _generate  # type: ignore[method-assign]
