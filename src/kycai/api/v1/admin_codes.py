"""Admin endpoint: mint a closed-test access code over HTTP.

One route — ``GET /api/v1/admin/codes/new`` — gated by the shared
secret in ``ADMIN_API_SECRET``. The endpoint mints a fresh code via
:func:`kycai.access.codes.mint_code` and returns the plaintext
exactly once in the response body (same contract as
``/admin code create`` in Telegram).

Why a separate surface vs. the Telegram ``/admin code`` subcommand:

* Operators can generate codes from a terminal or a deploy pipeline
  without opening Telegram and without carrying the bot token.
* The secret in the query string is the one ever-present credential;
  rotating it is a single ``.env`` edit + container recreate.

Security posture:

* The secret is compared in constant time (``secrets.compare_digest``)
  so a timing attack can't recover it byte-by-byte.
* The plaintext is NEVER logged — only the ``code_id`` UUID appears
  in the structlog event so operators can trace "which mint produced
  which activation" via the ``access.codes.activated`` log line.
* The URL contains the secret; callers are warned to not share it or
  paste it into chat logs / issue trackers.
"""

from __future__ import annotations

import secrets as _secrets
from datetime import datetime

import structlog
from fastapi import APIRouter, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from kycai.access.codes import mint_code
from kycai.config import get_settings

log = structlog.get_logger(__name__)

router = APIRouter(prefix="/admin/codes", tags=["admin-codes"])


class MintedCodeResponse(BaseModel):
    code: str = Field(description="25-char access code (dash-separated).")
    code_id: str = Field(description="UUID of the access_codes row.")
    max_uses: int = Field(description="How many times the code can be redeemed.")
    expires_at: datetime | None = Field(
        default=None,
        description="When the code itself becomes unusable (null = never).",
    )


def _authorize(secret: str) -> None:
    """Constant-time check against ``ADMIN_API_SECRET``.

    Returns nothing on success; raises :class:`HTTPException` with
    status 401 on mismatch, or 503 if the endpoint isn't configured
    (empty secret means "feature disabled" — fail closed).
    """
    expected = get_settings().admin_api_secret
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="admin_api_disabled",
        )
    # Reject mismatched byte lengths explicitly — compare_digest
    # still short-circuits on length but we want a predictable error.
    if not _secrets.compare_digest(secret.encode(), expected.encode()):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="bad_secret",
        )


@router.get(
    "/new",
    response_model=MintedCodeResponse,
    summary="Mint a fresh access code (admin only)",
    responses={
        401: {"description": "Secret missing or wrong."},
        503: {"description": "ADMIN_API_SECRET not configured in env."},
    },
)
async def mint_access_code(
    request: Request,
    secret: str = Query(..., description="ADMIN_API_SECRET (shared operator key)."),
    max_uses: int = Query(
        1, ge=1, le=1000, description="How many trials this code can activate."
    ),
    days: int | None = Query(
        None,
        ge=1,
        le=3650,
        description=(
            "Validity window of the code itself in days. Omit for a "
            "never-expiring code. Distinct from the 3-day trial that "
            "redemption grants."
        ),
    ),
    referral_code: str | None = Query(
        None,
        max_length=32,
        description=(
            "Optional referral code captured upstream (beta-bot). "
            "Stored on the access_codes row; applied to the user's "
            "account when they redeem the code in the main bot."
        ),
    ),
) -> MintedCodeResponse:
    """Mint a fresh closed-test access code.

    The response body contains the plaintext exactly once — persist
    it immediately (pipeline variable / 1Password / operator DM) and
    hand it to the end user. The DB stores only the SHA-256 hash, so
    a lost plaintext is genuinely lost.
    """
    _authorize(secret)

    session_factory = request.app.state.session_factory
    async with session_factory() as session:
        result = await mint_code(
            session,
            # The admin_tid column is bigint; HTTP callers don't have
            # a Telegram id, so mark the mint as "operator via API"
            # using a sentinel value so it's distinguishable in audits.
            admin_tid=0,
            max_uses=max_uses,
            valid_for_days=days,
            pending_referral_code=referral_code,
        )
        await session.commit()

    log.info(
        "admin_api.codes.minted",
        code_id=str(result.code_id),
        max_uses=max_uses,
        days=days,
        has_referral=bool(referral_code),
        client=request.client.host if request.client else "unknown",
    )
    return MintedCodeResponse(
        code=result.plaintext,
        code_id=str(result.code_id),
        max_uses=result.max_uses,
        expires_at=result.expires_at,
    )
