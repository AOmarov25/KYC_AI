"""Referral API endpoints (MVP)."""

from __future__ import annotations

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, Field
from uuid import UUID

from kycai.api.auth import require_api_auth
from kycai.config import get_settings
from kycai.profile.service import get_or_create_user
from kycai.referrals.service import ReferralService

router = APIRouter(prefix="/api/referrals", tags=["referrals"])


class ReferralSummaryResponse(BaseModel):
    referral_code: str
    referral_link: str
    pending_count: int
    qualified_count: int
    reward_days_total: int


class ApplyReferralRequest(BaseModel):
    code: str = Field(min_length=1, max_length=32)


class ApplyReferralResponse(BaseModel):
    status: str


class QualifyReferralResponse(BaseModel):
    status: str
    referral_id: UUID


@router.get("/me", response_model=ReferralSummaryResponse)
async def my_referral(
    request: Request,
    authorization: str | None = Header(default=None),
) -> ReferralSummaryResponse:
    if not get_settings().referral_enabled:
        raise HTTPException(status_code=404, detail="referrals disabled")
    auth = require_api_auth(authorization)
    session_factory = getattr(request.app.state, "session_factory", None)
    if session_factory is None:
        raise HTTPException(status_code=503, detail="session factory unavailable")

    svc = ReferralService()
    async with session_factory() as session:
        user = await get_or_create_user(session, auth.user_tid)
        summary = await svc.get_summary(session, user)
        await session.commit()

    return ReferralSummaryResponse(
        referral_code=summary.code,
        referral_link=f"ref_{summary.code}",
        pending_count=summary.pending,
        qualified_count=summary.qualified,
        reward_days_total=summary.reward_days_total,
    )


@router.post("/apply", response_model=ApplyReferralResponse)
async def apply_referral(
    payload: ApplyReferralRequest,
    request: Request,
    authorization: str | None = Header(default=None),
) -> ApplyReferralResponse:
    if not get_settings().referral_enabled:
        raise HTTPException(status_code=404, detail="referrals disabled")
    auth = require_api_auth(authorization)
    session_factory = getattr(request.app.state, "session_factory", None)
    if session_factory is None:
        raise HTTPException(status_code=503, detail="session factory unavailable")

    svc = ReferralService()
    try:
        async with session_factory() as session:
            user = await get_or_create_user(session, auth.user_tid)
            await svc.apply_code(session, user, payload.code)
            await session.commit()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return ApplyReferralResponse(status="pending")


@router.post("/qualify/{referral_id}", response_model=QualifyReferralResponse)
async def qualify_referral(
    referral_id: UUID,
    request: Request,
    authorization: str | None = Header(default=None),
) -> QualifyReferralResponse:
    if not get_settings().referral_enabled:
        raise HTTPException(status_code=404, detail="referrals disabled")
    require_api_auth(authorization, required_scopes={"ops:read"})
    session_factory = getattr(request.app.state, "session_factory", None)
    if session_factory is None:
        raise HTTPException(status_code=503, detail="session factory unavailable")

    svc = ReferralService()
    try:
        async with session_factory() as session:
            referral = await svc.qualify_referral(session, referral_id)
            await session.commit()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return QualifyReferralResponse(status=referral.status, referral_id=referral.id)
