from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from kycai.db.models import (
    Referral,
    ReferralReward,
    ReferralStatus,
    Subscription,
    User,
    UserReferralCode,
)


@dataclass(slots=True)
class ReferralSummary:
    code: str
    pending: int
    qualified: int
    reward_days_total: int


class ReferralService:
    """Domain service for the per-user referral code lifecycle.

    Convention: methods stage rows on *session* but never commit. The
    caller (Telegram handler, admin endpoint, ``activate_code``) owns
    the transaction boundary so referral writes can compose with the
    enclosing flow's commit / rollback.
    """

    def _new_code(self) -> str:
        return secrets.token_urlsafe(8).replace("-", "").replace("_", "")[:10].upper()

    async def ensure_referral_code(self, session: AsyncSession, user: User) -> str:
        rec = await session.scalar(
            sa.select(UserReferralCode).where(UserReferralCode.user_id == user.id)
        )
        if rec is not None:
            return rec.referral_code

        for _ in range(5):
            code = self._new_code()
            exists = await session.scalar(
                sa.select(UserReferralCode.user_id).where(UserReferralCode.referral_code == code)
            )
            if exists is None:
                session.add(UserReferralCode(user_id=user.id, referral_code=code, is_active=True))
                await session.flush()
                return code
        raise ValueError("failed to generate unique referral code")

    async def get_summary(self, session: AsyncSession, user: User) -> ReferralSummary:
        code = await self.ensure_referral_code(session, user)
        pending = await session.scalar(
            sa.select(sa.func.count(Referral.id)).where(
                Referral.referrer_user_id == user.id,
                Referral.status == ReferralStatus.pending,
            )
        )
        qualified = await session.scalar(
            sa.select(sa.func.count(Referral.id)).where(
                Referral.referrer_user_id == user.id,
                Referral.status == ReferralStatus.qualified,
            )
        )
        reward_total = await session.scalar(
            sa.select(sa.func.coalesce(sa.func.sum(ReferralReward.reward_value), 0)).where(
                ReferralReward.user_id == user.id,
                ReferralReward.reward_type == "pro_days",
            )
        )
        return ReferralSummary(
            code=code,
            pending=int(pending or 0),
            qualified=int(qualified or 0),
            reward_days_total=int(reward_total or 0),
        )

    async def apply_code(self, session: AsyncSession, user: User, code: str) -> Referral:
        clean = code.strip().upper()
        if not clean:
            raise ValueError("empty code")

        ref_code = await session.scalar(
            sa.select(UserReferralCode).where(
                UserReferralCode.referral_code == clean,
                UserReferralCode.is_active.is_(True),
            )
        )
        if ref_code is None:
            raise ValueError("invalid referral code")
        if ref_code.user_id == user.id:
            raise ValueError("self referral is not allowed")

        exists = await session.scalar(
            sa.select(Referral.id).where(Referral.referee_user_id == user.id)
        )
        if exists is not None:
            raise ValueError("referral already applied")

        referral = Referral(
            referrer_user_id=ref_code.user_id,
            referee_user_id=user.id,
            referral_code=clean,
            status=ReferralStatus.pending,
        )
        session.add(referral)
        await session.flush()
        return referral

    async def qualify_referral(
        self,
        session: AsyncSession,
        referral_id: UUID,
        *,
        referrer_days: int = 7,
        referee_days: int = 3,
    ) -> Referral:
        referral = await session.scalar(sa.select(Referral).where(Referral.id == referral_id))
        if referral is None:
            raise ValueError("referral not found")

        if referral.status == ReferralStatus.qualified:
            return referral
        if referral.status in {ReferralStatus.rejected, ReferralStatus.blocked}:
            raise ValueError("referral is not eligible for qualification")

        await self._grant_reward_days(
            session,
            referral_id=referral.id,
            user_id=referral.referrer_user_id,
            days=referrer_days,
            idempotency_key=f"referral:{referral.id}:referrer:{referrer_days}",
        )
        await self._grant_reward_days(
            session,
            referral_id=referral.id,
            user_id=referral.referee_user_id,
            days=referee_days,
            idempotency_key=f"referral:{referral.id}:referee:{referee_days}",
        )
        referral.status = ReferralStatus.qualified
        referral.qualified_at = datetime.now(timezone.utc)
        await session.flush()
        return referral

    async def qualify_for_referee(self, session: AsyncSession, referee_user_id) -> Referral | None:
        referral = await session.scalar(
            sa.select(Referral)
            .where(
                Referral.referee_user_id == referee_user_id,
                Referral.status == ReferralStatus.pending,
            )
            .order_by(Referral.created_at.asc())
        )
        if referral is None:
            return None
        return await self.qualify_referral(session, referral.id)

    async def _grant_reward_days(
        self,
        session: AsyncSession,
        *,
        referral_id: UUID,
        user_id,
        days: int,
        idempotency_key: str,
    ) -> None:
        existing = await session.scalar(
            sa.select(ReferralReward.id).where(ReferralReward.idempotency_key == idempotency_key)
        )
        if existing is not None:
            return

        reward = ReferralReward(
            referral_id=referral_id,
            user_id=user_id,
            reward_type="pro_days",
            reward_value=days,
            idempotency_key=idempotency_key,
        )
        session.add(reward)

        now = datetime.now(timezone.utc)
        sub = await session.scalar(
            sa.select(Subscription).where(
                Subscription.user_id == user_id,
                Subscription.active.is_(True),
            )
        )
        if sub is None:
            sub = Subscription(user_id=user_id, plan="pro", started_at=now, active=True)
            sub.expires_at = now + timedelta(days=days)
            session.add(sub)
            return

        base = sub.expires_at if sub.expires_at and sub.expires_at > now else now
        sub.expires_at = base + timedelta(days=days)
