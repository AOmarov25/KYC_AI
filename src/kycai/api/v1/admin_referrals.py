"""Admin endpoint: preflight-validate a referral code over HTTP.

One route — ``GET /api/v1/admin/referrals/validate`` — gated by the
shared secret in ``ADMIN_API_SECRET``. Returns whether the code maps
to an active row in ``user_referral_codes``. Used by the beta-bot to
give the user fast feedback before storing the code locally and
passing it through to ``/admin/codes/new``.

Security posture:

* Same secret + constant-time check as ``admin_codes.py``.
* Response NEVER discloses the owning telegram_id — exposing referrer
  identity would let an attacker enumerate active members. The body
  is just ``{exists: bool}``.
"""

from __future__ import annotations

import secrets as _secrets

import sqlalchemy as sa
import structlog
from fastapi import APIRouter, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from kycai.config import get_settings
from kycai.db.models import UserReferralCode

log = structlog.get_logger(__name__)

router = APIRouter(prefix="/admin/referrals", tags=["admin-referrals"])


class ReferralValidateResponse(BaseModel):
    exists: bool = Field(description="True if an active referral code matches.")


def _authorize(secret: str) -> None:
    expected = get_settings().admin_api_secret
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="admin_api_disabled",
        )
    if not _secrets.compare_digest(secret.encode(), expected.encode()):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="bad_secret",
        )


@router.get(
    "/validate",
    response_model=ReferralValidateResponse,
    summary="Check whether a referral code is active",
    responses={
        401: {"description": "Secret missing or wrong."},
        503: {"description": "ADMIN_API_SECRET not configured in env."},
    },
)
async def validate_referral_code(
    request: Request,
    secret: str = Query(..., description="ADMIN_API_SECRET (shared operator key)."),
    code: str = Query(..., min_length=1, max_length=32, description="Referral code."),
) -> ReferralValidateResponse:
    """Return ``{exists: bool}`` for *code*.

    Whitespace-stripped + uppercased before comparison so callers can
    pass user input verbatim. Inactive codes (``is_active=false``)
    count as non-existent — callers should not let a user attach to a
    deactivated referrer.
    """
    _authorize(secret)

    clean = code.strip().upper()
    if not clean:
        return ReferralValidateResponse(exists=False)

    session_factory = request.app.state.session_factory
    async with session_factory() as session:
        owner_id = await session.scalar(
            sa.select(UserReferralCode.user_id).where(
                UserReferralCode.referral_code == clean,
                UserReferralCode.is_active.is_(True),
            )
        )

    log.info(
        "admin_api.referrals.validated",
        code_prefix=clean[:3],
        exists=owner_id is not None,
        client=request.client.host if request.client else "unknown",
    )
    return ReferralValidateResponse(exists=owner_id is not None)
