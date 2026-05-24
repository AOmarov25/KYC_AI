"""Closed-test access codes.

The flow:

1. Admin mints a code via ``/admin code create`` →
   :func:`generate_code` returns a 25-char ``XXXXX-XXXXX-XXXXX-XXXXX-XXXXX``
   plaintext that is shown in the admin's Telegram reply **once** and
   hashed before persistence (so DB dumps alone can't leak active
   codes).
2. User, while in the ``TrialOnboarding.waiting_code`` FSM state,
   sends the code as a plain message. :func:`activate_code`
   validates + consumes the code in a single DB transaction, sets
   ``users.plan='enterprise'`` and ``users.trial_expires_at=now+3d``,
   inserts a ``Subscription`` row, invalidates the Redis plan cache,
   and returns ``(ok=True, reason="ok", trial_until)``.
3. Failed attempts are logged to ``access_code_attempts``; 5 failures
   in 10 minutes temporarily lock the user out (``rate_limited``).

Keep the surface small — this module is pure logic, no aiogram. The
Telegram handlers in ``kycai.telegram.onboarding`` + the admin
subcommand import from here.
"""

from __future__ import annotations

import hashlib
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Literal
from uuid import UUID

import sqlalchemy as sa
import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from kycai.config import get_settings
from kycai.db.models import (
    AccessCode,
    AccessCodeAttempt,
    Subscription,
    SubscriptionEvent,
    User,
    UserPlan,
)
from kycai.db.queries import invalidate_plan_cache

log = structlog.get_logger(__name__)


# ── code format ───────────────────────────────────────────────────────────────

_CODE_ALPHABET = "ABCDEFGHIJKLMNPQRSTUVWXYZ0123456789"  # no "O" — reads like 0
_CODE_PATTERN = re.compile(r"^[A-Z0-9]{5}(?:-[A-Z0-9]{5}){4}$")


def normalize_code(raw: str) -> str:
    """Uppercase, strip separators, re-chunk 25 → ``XXXXX-XXXXX-...``.

    Returns the input uppercased if it doesn't normalise to 25
    alphanumerics — the caller is expected to follow up with
    :func:`is_valid_format` before trusting the string.
    """
    raw = (raw or "").strip().upper()
    if not raw:
        return ""
    compact = re.sub(r"[^A-Z0-9]+", "", raw)
    if len(compact) == 25:
        chunks = [compact[i : i + 5] for i in range(0, 25, 5)]
        return "-".join(chunks)
    return raw


def is_valid_format(raw: str) -> bool:
    return bool(_CODE_PATTERN.fullmatch(normalize_code(raw)))


def generate_code() -> str:
    """Return a fresh ``XXXXX-XXXXX-XXXXX-XXXXX-XXXXX`` plaintext.

    Uses :mod:`secrets` so the entropy source is the OS CSPRNG. With
    the 33-character alphabet and 25 characters of payload the search
    space is ~2^126 — indistinguishable from random for any realistic
    brute-force budget.
    """
    chunks = [
        "".join(secrets.choice(_CODE_ALPHABET) for _ in range(5)) for _ in range(5)
    ]
    return "-".join(chunks)


def hash_code(raw: str) -> bytes:
    """SHA-256 over ``{salt}:{normalised_code}``.

    The salt is the process-wide ``ACCESS_CODE_SALT`` setting so
    hashes computed at ``/admin code create`` time round-trip to the
    same value at redemption time, but a DB dump alone is not enough
    to rainbow-table the plaintext back out.
    """
    salt = get_settings().access_code_salt
    normalised = normalize_code(raw)
    return hashlib.sha256(f"{salt}:{normalised}".encode()).digest()


# ── activation ────────────────────────────────────────────────────────────────


Reason = Literal[
    "ok",
    "not_found",
    "status_used",
    "status_revoked",
    "status_expired",
    "expired",
    "used_up",
    "invalid_format",
    "rate_limited",
    "already_active",
    "internal_error",
]


@dataclass(frozen=True)
class ActivationResult:
    """Outcome of an :func:`activate_code` call — stable contract for handlers."""

    ok: bool
    reason: Reason
    trial_until: datetime | None = None


async def is_rate_limited(session: AsyncSession, telegram_id: int) -> bool:
    """True if *telegram_id* has ≥ ``attempt_limit`` failed attempts
    inside the last ``attempt_window_min`` minutes.

    Successful attempts don't count towards the limit — once the user
    activates a valid code the counter is irrelevant.
    """
    s = get_settings()
    window_start = datetime.now(timezone.utc) - timedelta(
        minutes=s.access_code_attempt_window_min
    )
    count = await session.scalar(
        sa.select(sa.func.count())
        .select_from(AccessCodeAttempt)
        .where(
            AccessCodeAttempt.telegram_id == telegram_id,
            AccessCodeAttempt.success.is_(False),
            AccessCodeAttempt.created_at >= window_start,
        )
    )
    return int(count or 0) >= s.access_code_attempt_limit


async def log_attempt(
    session: AsyncSession, telegram_id: int, *, success: bool, reason: str
) -> None:
    """Persist a redemption attempt — caller owns the transaction."""
    session.add(
        AccessCodeAttempt(
            telegram_id=telegram_id, success=success, reason=reason
        )
    )


async def activate_code(
    session: AsyncSession,
    redis: Any,
    telegram_id: int,
    raw_code: str,
    *,
    fallback_referral_code: str | None = None,
) -> ActivationResult:
    """Redeem *raw_code* for *telegram_id* end-to-end.

    On success: the user's ``plan`` becomes ``enterprise``,
    ``trial_expires_at`` is set to ``now + trial_days`` days, a
    ``Subscription`` row is created, a ``SubscriptionEvent`` of type
    ``trial_started`` is logged, the Redis plan cache is invalidated,
    and the :data:`AccessCode` row's ``current_uses`` is incremented
    (flipping to ``used`` once capped).

    Already-active trial users get ``reason="already_active"`` so the
    handler can render a friendly "you're already on trial" message
    instead of double-charging the code.

    ``session`` is committed by the caller — this function stages
    everything in one transaction but does not itself call
    ``session.commit``. All branches return an :class:`ActivationResult`
    so the caller can pattern-match.

    ``fallback_referral_code`` lets a caller supply a referral code
    that the user typed directly into the main bot (``/ref CODE`` or
    ``/start ref_XXXX``) when the access-code itself doesn't carry
    one. The access-code's ``pending_referral_code`` always wins —
    fallback only applies when that column is empty.
    """
    s = get_settings()

    # Cheap pre-check before any DB work.
    if not is_valid_format(raw_code):
        await log_attempt(session, telegram_id, success=False, reason="invalid_format")
        return ActivationResult(ok=False, reason="invalid_format")

    if await is_rate_limited(session, telegram_id):
        await log_attempt(session, telegram_id, success=False, reason="rate_limited")
        return ActivationResult(ok=False, reason="rate_limited")

    # Resolve the user + short-circuit if they're already on a trial.
    user = await session.scalar(
        sa.select(User).where(User.telegram_id == telegram_id)
    )
    now = datetime.now(timezone.utc)
    if user is not None and user.trial_expires_at is not None and user.trial_expires_at > now:
        await log_attempt(session, telegram_id, success=False, reason="already_active")
        return ActivationResult(
            ok=False, reason="already_active", trial_until=user.trial_expires_at
        )

    # Fetch + lock the code row.
    code_hash = hash_code(raw_code)
    code = await session.scalar(
        sa.select(AccessCode)
        .where(AccessCode.code_hash == code_hash)
        .with_for_update()
    )
    if code is None:
        await log_attempt(session, telegram_id, success=False, reason="not_found")
        return ActivationResult(ok=False, reason="not_found")

    if code.status != "active":
        await log_attempt(
            session,
            telegram_id,
            success=False,
            reason=f"status_{code.status}",
        )
        return ActivationResult(ok=False, reason=f"status_{code.status}")  # type: ignore[arg-type]

    if code.expires_at is not None and code.expires_at < now:
        code.status = "expired"
        await log_attempt(session, telegram_id, success=False, reason="expired")
        return ActivationResult(ok=False, reason="expired")

    if code.current_uses >= code.max_uses:
        code.status = "used"
        await log_attempt(session, telegram_id, success=False, reason="used_up")
        return ActivationResult(ok=False, reason="used_up")

    # Commit the redemption. Re-fetch/insert the user row so we can set
    # the new plan + trial window atomically.
    if user is None:
        user = User(telegram_id=telegram_id)
        session.add(user)
        await session.flush()

    trial_until = now + timedelta(days=s.trial_days)
    old_plan = user.plan.value if isinstance(user.plan, UserPlan) else str(user.plan)
    user.plan = UserPlan.enterprise
    user.trial_expires_at = trial_until

    session.add(
        Subscription(
            user_id=user.id,
            plan="enterprise",
            started_at=now,
            expires_at=trial_until,
            active=True,
        )
    )
    session.add(
        SubscriptionEvent(
            user_id=user.id,
            event_type="trial_started",
            old_plan=old_plan,
            new_plan="enterprise",
            event_metadata={"access_code_id": str(code.id), "trial_days": s.trial_days},
        )
    )

    code.current_uses += 1
    if code.current_uses >= code.max_uses:
        code.status = "used"

    # Carry-over referral from beta-bot. Best-effort: a bad / self / dup
    # ref code never blocks the activation itself — we just log and
    # move on. Idempotency is double-locked: ``apply_code`` enforces
    # one-referee-row uniqueness, and we stamp ``pending_referral_applied_at``
    # so a multi-use code's second redeemer doesn't re-trigger.
    referral_to_apply: str | None = (
        code.pending_referral_code if code.pending_referral_applied_at is None else None
    )
    referral_source = "access_code"
    if referral_to_apply is None and fallback_referral_code:
        referral_to_apply = fallback_referral_code.strip().upper() or None
        referral_source = "fallback"
    if referral_to_apply:
        try:
            from kycai.referrals.service import ReferralService

            await ReferralService().apply_code(
                session, user, referral_to_apply
            )
            if referral_source == "access_code":
                code.pending_referral_applied_at = now
            log.info(
                "access.codes.referral_applied",
                code_id=str(code.id),
                telegram_id=telegram_id,
                source=referral_source,
            )
        except ValueError as exc:
            log.info(
                "access.codes.referral_apply_skipped",
                code_id=str(code.id),
                telegram_id=telegram_id,
                reason=str(exc),
                source=referral_source,
            )

    await log_attempt(session, telegram_id, success=True, reason="ok")

    # Redis cache lives outside the SA transaction; invalidate here so
    # the NEXT get_user_plan call sees "enterprise" instead of the
    # old cached value. Failure to reach Redis is non-fatal — the cache
    # TTL (5 min) is the safety net.
    try:
        await invalidate_plan_cache(redis, telegram_id)
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "access.codes.cache_invalidate_failed",
            telegram_id=telegram_id,
            error=str(exc),
        )

    log.info(
        "access.codes.activated",
        telegram_id=telegram_id,
        trial_until=trial_until.isoformat(),
        code_id=str(code.id),
    )
    return ActivationResult(ok=True, reason="ok", trial_until=trial_until)


# ── admin helpers ─────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class MintResult:
    plaintext: str
    code_id: UUID
    max_uses: int
    expires_at: datetime | None


async def mint_code(
    session: AsyncSession,
    *,
    admin_tid: int,
    max_uses: int = 1,
    valid_for_days: int | None = None,
    pending_referral_code: str | None = None,
) -> MintResult:
    """Mint a new access code — returns the plaintext ONCE.

    The caller is responsible for surfacing the plaintext to the admin
    (Telegram reply) and committing the session. We persist only the
    hash plus the metadata (max_uses, expires_at) so a dump of the DB
    is not enough to reuse an unredeemed code.

    ``pending_referral_code`` is the beta-bot-captured referral code
    that should be applied at redemption time (see migration 0030).
    Stored verbatim after a strip/upper normalisation; existence is
    not validated here — the admin endpoint's preflight handles that.
    """
    plaintext = generate_code()
    now = datetime.now(timezone.utc)
    expires_at = (
        now + timedelta(days=valid_for_days) if valid_for_days is not None else None
    )
    pending_ref = (pending_referral_code or "").strip().upper() or None
    code = AccessCode(
        code_hash=hash_code(plaintext),
        status="active",
        max_uses=max_uses,
        current_uses=0,
        expires_at=expires_at,
        created_by_tid=admin_tid,
        pending_referral_code=pending_ref,
    )
    session.add(code)
    await session.flush()
    log.info(
        "access.codes.minted",
        admin_tid=admin_tid,
        code_id=str(code.id),
        max_uses=max_uses,
        expires_at=expires_at.isoformat() if expires_at else None,
        has_referral=pending_ref is not None,
    )
    return MintResult(
        plaintext=plaintext,
        code_id=code.id,
        max_uses=max_uses,
        expires_at=expires_at,
    )


async def revoke_code_by_prefix(
    session: AsyncSession, prefix: str
) -> int:
    """Revoke every active code whose plaintext begins with *prefix*.

    We can't search by plaintext prefix on stored hashes — there's no
    map from prefix to hash. So the admin is expected to pass the
    ``code_id`` UUID (or a UUID prefix) instead. The function is kept
    here so the admin subcommand's call-site is symmetric.
    """
    # Match on code.id as UUID text prefix — cheap enough that we
    # don't need a functional index for the admin tool.
    stmt = (
        sa.update(AccessCode)
        .where(sa.cast(AccessCode.id, sa.String).ilike(f"{prefix.lower()}%"))
        .where(AccessCode.status == "active")
        .values(status="revoked")
    )
    result = await session.execute(stmt)
    return int(result.rowcount or 0)


async def list_active_codes(
    session: AsyncSession, limit: int = 20
) -> list[AccessCode]:
    stmt = (
        sa.select(AccessCode)
        .where(AccessCode.status == "active")
        .order_by(AccessCode.created_at.desc())
        .limit(limit)
    )
    return list((await session.scalars(stmt)).all())
