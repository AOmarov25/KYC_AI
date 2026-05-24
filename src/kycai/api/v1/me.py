"""Public REST API: /api/v1/me + /api/v1/health + /api/v1/api-keys.

Phase 11B Commit 11. Management endpoints for the authenticated user:
plan info, rate-limit usage snapshot, liveness check, and API-key
lifecycle (create / list / revoke).

Security seams
--------------
* API-key management endpoints require ``vault:admin`` scope. The
  rationale from the Phase 11 brief: API keys themselves must NOT
  be able to create more API keys (prevents privilege escalation).
  Since JWT-issued bearers don't carry ``vault:admin`` by default
  either, they effectively become an admin-only management surface
  — revisit in Phase 11.5 if UX needs loosen this.
* The secret is shown **once** at creation (``ApiKeyCreatedResponse``).
  Subsequent GETs return the display prefix only.
* Delete sets ``revoked_at``; rows are not physically removed (audit).

The list endpoint filters by ``revoked_at IS NULL`` so revoked keys
don't clutter the response; a future expansion can add a
``?include_revoked=1`` query param.
"""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from kycai.api.api_keys import generate_api_key
from kycai.api.v1._deps import authorize
from kycai.config.plans import get_vault_api_limits
from kycai.db.models import UserApiKey
from kycai.rate_limit.limiter import (
    get_vault_api_usage,
    subject_id_from_auth,
)

router = APIRouter(tags=["vault-me"])


# Scope taxonomy — API keys carry this, JWT can too.
_SCOPE_ADMIN = "vault:admin"
_ALLOWED_SCOPES = {"vault:read", "vault:write", _SCOPE_ADMIN}


# ── /me + /health + /me/usage ───────────────────────────────────────────────


class VaultApiLimits(BaseModel):
    """Explicit limit payload (``None`` on every field for enterprise)."""

    rpm: int | None = None
    rpm_burst: int | None = None
    rpd: int | None = None
    tpd: int | None = None


class VaultApiUsage(BaseModel):
    """Current-window counters: rpm (this minute), rpd (today), tpd (today)."""

    rpm: int = 0
    rpd: int = 0
    tpd: int = 0


class MeResponse(BaseModel):
    user_id: UUID
    telegram_id: int | None
    plan: str
    auth_method: str
    vault_api_limits: VaultApiLimits


class UsageResponse(BaseModel):
    user_id: UUID
    plan: str
    vault_api_limits: VaultApiLimits
    current_usage: VaultApiUsage


class HealthResponse(BaseModel):
    status: str = "ok"
    version: str = "v1"


@router.get("/me", response_model=MeResponse)
async def get_me(
    request: Request,
    authorization: str | None = Header(default=None),
) -> MeResponse:
    ctx = await authorize(
        request, authorization, required_scopes={"vault:read"}
    )
    try:
        plan = str(ctx.user.plan)
        return MeResponse(
            user_id=ctx.user.id,
            telegram_id=ctx.user.telegram_id,
            plan=plan,
            auth_method=ctx.auth.auth_method,
            vault_api_limits=VaultApiLimits(**get_vault_api_limits(plan)),
        )
    finally:
        await ctx.session.close()


@router.get("/me/usage", response_model=UsageResponse)
async def get_usage(
    request: Request,
    authorization: str | None = Header(default=None),
) -> UsageResponse:
    ctx = await authorize(
        request, authorization, required_scopes={"vault:read"}, rate_limit=False
    )
    try:
        plan = str(ctx.user.plan)
        sub_type, sub_id = subject_id_from_auth(ctx.auth)
        usage = await get_vault_api_usage(ctx.redis, sub_id, sub_type)
        return UsageResponse(
            user_id=ctx.user.id,
            plan=plan,
            vault_api_limits=VaultApiLimits(**get_vault_api_limits(plan)),
            current_usage=VaultApiUsage(**usage),
        )
    finally:
        await ctx.session.close()


@router.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    """Public liveness probe. No auth, no rate limit.

    The app-level /health/ready endpoint (in main.py) covers readiness
    checks with dependencies; /api/v1/health is deliberately narrow —
    "the v1 router tree is reachable" — so a load balancer can point
    at it without touching Postgres/Redis.
    """
    return HealthResponse()


# ── /api-keys management ─────────────────────────────────────────────────────


class ApiKeyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    scopes: list[str] = Field(
        default_factory=lambda: ["vault:read", "vault:write"], max_length=8
    )
    expires_at: datetime | None = Field(
        default=None,
        description="Optional ISO-8601 timestamp. NULL = never expires.",
    )


class ApiKeyCreatedResponse(BaseModel):
    id: UUID
    key: str = Field(
        description="Full ck_live_ secret. Shown ONCE; copy and store now."
    )
    name: str
    key_prefix: str
    scopes: list[str]
    created_at: datetime
    expires_at: datetime | None
    warning: str = (
        "Store this key securely. It will not be shown again. "
        "If you lose it, revoke and create a new one."
    )


class ApiKeyListItem(BaseModel):
    id: UUID
    name: str
    key_prefix: str
    scopes: list[str]
    created_at: datetime
    last_used_at: datetime | None
    expires_at: datetime | None


class ApiKeyListResponse(BaseModel):
    keys: list[ApiKeyListItem]
    total: int


class ApiKeyRevokedResponse(BaseModel):
    id: UUID
    revoked_at: datetime


@router.get("/api-keys", response_model=ApiKeyListResponse)
async def list_api_keys(
    request: Request,
    authorization: str | None = Header(default=None),
) -> ApiKeyListResponse:
    """List the authenticated user's active API keys.

    Hash never appears in the response. Revoked rows are excluded.
    """
    ctx = await authorize(
        request, authorization, required_scopes={_SCOPE_ADMIN}
    )
    try:
        stmt = (
            select(UserApiKey)
            .where(
                UserApiKey.user_id == ctx.user.id,
                UserApiKey.revoked_at.is_(None),
            )
            .order_by(UserApiKey.created_at.desc())
        )
        rows = list((await ctx.session.execute(stmt)).scalars().all())
        return ApiKeyListResponse(
            keys=[
                ApiKeyListItem(
                    id=r.id,
                    name=r.name,
                    key_prefix=r.key_prefix,
                    scopes=list(r.scopes or []),
                    created_at=r.created_at,
                    last_used_at=r.last_used_at,
                    expires_at=r.expires_at,
                )
                for r in rows
            ],
            total=len(rows),
        )
    finally:
        await ctx.session.close()


@router.post(
    "/api-keys",
    response_model=ApiKeyCreatedResponse,
    status_code=201,
)
async def create_api_key(
    payload: ApiKeyCreate,
    request: Request,
    authorization: str | None = Header(default=None),
) -> ApiKeyCreatedResponse:
    """Create a new API key for the authenticated user.

    The full ``ck_live_`` secret is returned ONCE in the response body
    and never persisted. Caller must save it before the connection
    closes; there is no reveal endpoint.
    """
    ctx = await authorize(
        request, authorization, required_scopes={_SCOPE_ADMIN}
    )
    try:
        # Validate scopes: only members of the vault:* taxonomy are
        # storable. ops:* and anything else is rejected so we don't
        # accidentally mint a key with JWT-only scope.
        invalid = [s for s in payload.scopes if s not in _ALLOWED_SCOPES]
        if invalid:
            raise HTTPException(
                status_code=400,
                detail=f"unsupported_scopes: {','.join(sorted(invalid))}",
            )
        if not payload.scopes:
            raise HTTPException(status_code=400, detail="no_scopes")

        full_key, prefix, digest = generate_api_key()
        row = UserApiKey(
            user_id=ctx.user.id,
            name=payload.name,
            key_prefix=prefix,
            key_hash=digest,
            scopes=list(payload.scopes),
            expires_at=payload.expires_at,
        )
        ctx.session.add(row)
        await ctx.session.commit()
        await ctx.session.refresh(row)

        return ApiKeyCreatedResponse(
            id=row.id,
            key=full_key,
            name=row.name,
            key_prefix=row.key_prefix,
            scopes=list(row.scopes),
            created_at=row.created_at,
            expires_at=row.expires_at,
        )
    finally:
        await ctx.session.close()


@router.delete("/api-keys/{key_id}", response_model=ApiKeyRevokedResponse)
async def revoke_api_key(
    key_id: UUID,
    request: Request,
    authorization: str | None = Header(default=None),
) -> ApiKeyRevokedResponse:
    """Revoke a key by setting ``revoked_at``.

    Cross-user revokes 404 for the same existence-leak reason as the
    note endpoints. Already-revoked keys also 404 (they don't appear
    in the ``revoked_at IS NULL`` filter).
    """
    ctx = await authorize(
        request, authorization, required_scopes={_SCOPE_ADMIN}
    )
    try:
        stmt = select(UserApiKey).where(
            UserApiKey.id == key_id,
            UserApiKey.user_id == ctx.user.id,
            UserApiKey.revoked_at.is_(None),
        )
        row = (await ctx.session.execute(stmt)).scalar_one_or_none()
        if row is None:
            raise HTTPException(status_code=404, detail="api_key_not_found")

        now = datetime.now(timezone.utc)
        row.revoked_at = now
        await ctx.session.commit()
        return ApiKeyRevokedResponse(id=row.id, revoked_at=now)
    finally:
        await ctx.session.close()
