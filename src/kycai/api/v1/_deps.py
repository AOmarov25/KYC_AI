"""Shared dependency helpers for /api/v1 routers (Phase 11B).

Centralises the common prefix every vault endpoint needs:

1. Pull the async session factory + Redis client off ``app.state``
   (or 503 if the lifespan hasn't finished wiring them).
2. Dispatch auth via :func:`kycai.api.auth.require_api_auth_async` —
   API-key bearers land directly in the DB path, JWT bearers delegate
   to the sync validator.
3. Resolve the ``User`` row:
   * API-key path → ``auth.user_id`` is already set by
     ``authenticate_api_key``; look the user up without mutating state.
   * JWT path → use the canonical ``get_or_create_user`` helper.
4. Apply the Phase 11A ``vault_api`` rate limit + burst guard.

The routers stay tiny: they call :func:`auth_and_gate` and then the
vault repository. All error translation (auth, rate-limit, vault) is
handled centrally by FastAPI exception handlers registered in
:mod:`kycai.api.error_handlers` + :mod:`kycai.api.v1._errors`.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kycai.api.auth import AuthContext, require_api_auth_async
from kycai.config import get_settings
from kycai.db.models import User
from kycai.observability.api_v1_metrics import observe_rate_limit_hit
from kycai.profile.service import get_or_create_user
from kycai.rate_limit.limiter import (
    RateLimitError,
    check_vault_api_request_limit,
    subject_id_from_auth,
)
from kycai.vault.repository import VaultRepository


@dataclass(slots=True)
class V1Context:
    """Bundle of everything a /api/v1 handler needs post-auth.

    The router uses :func:`authorize` to obtain this, then reaches
    into ``session`` for DB work, ``user`` for scoping, ``auth`` for
    scopes, and ``repo`` for vault operations. A single dataclass
    means handlers don't have to keep 6 positional parameters in
    sync as the deps evolve.
    """

    auth: AuthContext
    user: User
    session: AsyncSession
    redis: Any
    repo: VaultRepository


def _get_session_factory(request: Request):
    factory = getattr(request.app.state, "session_factory", None)
    if factory is None:
        raise HTTPException(status_code=503, detail="session factory unavailable")
    return factory


def _get_redis(request: Request):
    redis = getattr(request.app.state, "redis", None)
    if redis is None:
        raise HTTPException(status_code=503, detail="redis unavailable")
    return redis


async def _resolve_user(session: AsyncSession, auth: AuthContext) -> User:
    """Fetch the ``users`` row for the authenticated context.

    API-key path: ``auth.user_id`` is already set — look the row up
    directly. **We intentionally do NOT call get_or_create_user here**:
    the whole point of issuing an API key is that the user exists at
    creation time, so an auth hit that can't find its user is an
    integrity error, not a silent auto-provision.

    JWT path: fall back to the canonical
    :func:`kycai.profile.service.get_or_create_user` which will
    create the row + provision LiteLLM keys on first contact.
    """
    if auth.auth_method == "api_key" and auth.user_id is not None:
        stmt = select(User).where(User.id == auth.user_id)
        user = (await session.execute(stmt)).scalar_one_or_none()
        if user is None:
            # API-key row referenced a user that no longer exists.
            # Treat as auth failure — we don't want to leak the fact
            # that the key was valid at some point.
            raise HTTPException(status_code=401, detail="invalid_api_key")
        return user

    # JWT path — user_tid is authoritative.
    return await get_or_create_user(session, auth.user_tid)


async def authorize(
    request: Request,
    authorization: str | None,
    *,
    required_scopes: set[str] | None = None,
    rate_limit: bool = True,
) -> V1Context:
    """Auth + user resolve + rate-limit gate for a /api/v1 handler.

    This is a one-shot helper for the "happy path" prefix of any
    vault route. Raises:
    * :class:`~kycai.api.auth.AuthError` — invalid / expired /
      insufficient-scope API key (→ 401/403 via Phase 11A adapter).
    * :class:`HTTPException` — missing bearer / malformed JWT
      (→ 401 via FastAPI default) or missing app.state deps (→ 503).
    * :class:`~kycai.rate_limit.limiter.RateLimitError` — rpm/rpd/
      burst exhaustion (→ 429 + Retry-After via Phase 11A adapter).

    Returns a :class:`V1Context` ready for the router to use.

    The caller owns the AsyncSession; the helper opens it via the
    factory and returns it inside the context, but it's **the
    router's job** to close it. FastAPI route handlers are naturally
    scoped to a request so the session closes when the handler
    returns; for multi-step flows the router should use
    ``async with session_factory() as session`` itself.
    """
    factory = _get_session_factory(request)
    redis = _get_redis(request)

    session: AsyncSession = factory()
    try:
        auth = await require_api_auth_async(
            authorization,
            session=session,
            required_scopes=required_scopes,
        )
        # Stash for the metrics middleware so it can emit
        # auth_method=jwt|api_key on the per-request Counter without
        # having to re-run auth.
        request.state.auth_method = auth.auth_method

        user = await _resolve_user(session, auth)

        if rate_limit:
            sub_type, sub_id = subject_id_from_auth(auth)
            plan = str(user.plan)
            try:
                await check_vault_api_request_limit(
                    redis, sub_id, sub_type, plan
                )
            except RateLimitError as exc:
                # Metric BEFORE re-raise so the 429 path gets the
                # observation regardless of whether the HTTP adapter
                # short-circuits the request.
                observe_rate_limit_hit(
                    limit_type=exc.limit_type or "unknown",
                    tier=plan,
                )
                raise

        settings = get_settings()
        repo = VaultRepository(session, Path(settings.workspace_root))
        return V1Context(
            auth=auth,
            user=user,
            session=session,
            redis=redis,
            repo=repo,
        )
    except BaseException:
        # If anything in the prefix fails (auth, user lookup, rate
        # limit) we must close the session — otherwise we leak a
        # connection per failed request.
        await session.close()
        raise
