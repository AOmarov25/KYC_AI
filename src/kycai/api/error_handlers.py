"""HTTP adapters for Phase 11A auth and rate-limit errors.

These are FastAPI :py:meth:`FastAPI.add_exception_handler` callbacks
that translate domain exceptions into a uniform JSON error envelope:

    {"error": {"code": "...", "message": "...", ...extras}}

Why exception handlers and not middleware
------------------------------------------
The Phase 11 recon concluded (see logs/phase-11-infra-recon.md,
addendum F-2) that a FastAPI exception_handler is the right place
to centralise this translation: dispatch happens on every request
without wrapping the call graph, and handler code sees the concrete
exception instance rather than having to introspect a generic
``Exception``.

Legacy compatibility
--------------------
``RateLimitError`` accepts two shapes:
* Legacy: a positional string message from the Telegram limiter; the
  structured fields (``limit_type`` / ``limit_value`` / ``retry_after``)
  are ``None``. The adapter emits a generic 429 with no Retry-After.
* Phase 11: kwargs-populated structured form. The adapter emits a
  specific ``rate_limit_exceeded`` envelope plus ``Retry-After`` and
  ``X-RateLimit-*`` response headers.
"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from kycai.api.auth import AuthError
from kycai.rate_limit.limiter import RateLimitError


async def rate_limit_exception_handler(
    request: Request, exc: RateLimitError
) -> JSONResponse:
    """Translate a RateLimitError into a 429 response."""
    limit_type = exc.limit_type or "unknown"
    limit_value = exc.limit_value
    retry_after = exc.retry_after

    body: dict[str, object] = {
        "error": {
            "code": "rate_limit_exceeded",
            "message": f"Rate limit exceeded: {limit_type}",
            "limit_type": limit_type,
        }
    }
    if limit_value is not None:
        body["error"]["limit"] = limit_value
    if retry_after is not None:
        body["error"]["retry_after_seconds"] = retry_after

    headers: dict[str, str] = {}
    if retry_after is not None:
        headers["Retry-After"] = str(retry_after)
    if exc.limit_type is not None:
        headers["X-RateLimit-Type"] = str(exc.limit_type)
    if limit_value is not None:
        headers["X-RateLimit-Limit"] = str(limit_value)

    return JSONResponse(status_code=429, content=body, headers=headers)


async def auth_exception_handler(
    request: Request, exc: AuthError
) -> JSONResponse:
    """Translate an AuthError into a 401/403 JSON response."""
    body = {
        "error": {
            "code": exc.code,
            "message": exc.message,
        }
    }
    headers: dict[str, str] = {}
    if exc.status_code == 401:
        # Signal to clients (and standards-compliant user-agents) that
        # a bearer credential is expected on this resource.
        headers["WWW-Authenticate"] = "Bearer"

    return JSONResponse(status_code=exc.status_code, content=body, headers=headers)


def register_api_error_handlers(app: FastAPI) -> None:
    """Wire the Phase 11A error handlers onto *app*.

    Call once from :func:`kycai.main.create_app` before routers are
    mounted so the handlers observe exceptions raised anywhere in the
    request lifecycle.
    """
    app.add_exception_handler(RateLimitError, rate_limit_exception_handler)
    app.add_exception_handler(AuthError, auth_exception_handler)
