"""Vault-exception → HTTP envelope adapter (Phase 11B).

Complements :mod:`kycai.api.error_handlers` (which handles auth +
rate-limit exceptions from Phase 11A). These handlers translate the
vault repository's domain exceptions into the uniform JSON envelope:

    {"error": {"code": "...", "message": "...", ...extras}}

Status codes follow the Phase 11 brief (§Commit 6 error mapping):

* ``NoteNotFound``        → 404 ``note_not_found``
* ``VaultQuotaExceeded``  → 402 ``quota_exceeded`` + quota details
* ``RevisionConflict``    → 409 ``version_conflict`` + expected/actual
* ``VaultFeatureDisabled`` → 403 ``feature_disabled`` (tier gate)
* ``RevisionNotFound``    → 404 ``revision_not_found``
* ``VaultError`` (base)   → 400 ``invalid_input`` (fallback)

A deliberate choice: we return 404 (not 403) for cross-user note
lookups. ``get_note_by_slug_or_id`` filters by ``user_id`` so a
cross-user probe raises ``NoteNotFound`` just like an unknown
identifier — same response shape, no existence leak.
"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from kycai.vault.repository import (
    NoteNotFound,
    RevisionConflict,
    RevisionNotFound,
    VaultError,
    VaultFeatureDisabled,
    VaultQuotaExceeded,
)


def _envelope(code: str, message: str, **extras: object) -> dict[str, object]:
    body: dict[str, object] = {"code": code, "message": message}
    body.update(extras)
    return {"error": body}


async def note_not_found_handler(request: Request, exc: NoteNotFound) -> JSONResponse:
    return JSONResponse(
        status_code=404,
        content=_envelope("note_not_found", str(exc)),
    )


async def revision_not_found_handler(
    request: Request, exc: RevisionNotFound
) -> JSONResponse:
    return JSONResponse(
        status_code=404,
        content=_envelope("revision_not_found", str(exc)),
    )


async def quota_exceeded_handler(
    request: Request, exc: VaultQuotaExceeded
) -> JSONResponse:
    return JSONResponse(
        status_code=402,
        content=_envelope(
            "quota_exceeded",
            str(exc),
            limit_type=exc.limit_type,
            current=exc.current,
            maximum=exc.maximum,
        ),
    )


async def revision_conflict_handler(
    request: Request, exc: RevisionConflict
) -> JSONResponse:
    return JSONResponse(
        status_code=409,
        content=_envelope(
            "version_conflict",
            str(exc),
            expected_revision=exc.expected,
            actual_revision=exc.actual,
            note_id=str(exc.note_id),
        ),
    )


async def feature_disabled_handler(
    request: Request, exc: VaultFeatureDisabled
) -> JSONResponse:
    return JSONResponse(
        status_code=403,
        content=_envelope("feature_disabled", str(exc)),
    )


async def vault_error_handler(request: Request, exc: VaultError) -> JSONResponse:
    # Base-class fallback — hit only if a new subclass ships without
    # its own handler. 400 keeps us safe by default (vs 500) and the
    # code/message surface the concrete class name.
    return JSONResponse(
        status_code=400,
        content=_envelope("invalid_input", str(exc) or exc.__class__.__name__),
    )


def register_vault_error_handlers(app: FastAPI) -> None:
    """Wire the vault-domain exception handlers onto *app*.

    Register the most specific handlers first; FastAPI picks the
    handler registered for the concrete class, but the base
    ``VaultError`` fallback catches anything the subclasses miss.
    """
    app.add_exception_handler(NoteNotFound, note_not_found_handler)
    app.add_exception_handler(RevisionNotFound, revision_not_found_handler)
    app.add_exception_handler(VaultQuotaExceeded, quota_exceeded_handler)
    app.add_exception_handler(RevisionConflict, revision_conflict_handler)
    app.add_exception_handler(VaultFeatureDisabled, feature_disabled_handler)
    app.add_exception_handler(VaultError, vault_error_handler)
