"""Profile service — async DB operations for users, profiles, settings."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from kycai.db.models import User, UserProfile, UserSettings

log = logging.getLogger(__name__)


async def find_user_id_by_telegram(
    session: AsyncSession, telegram_id: int
) -> uuid.UUID | None:
    """Lookup-only: return ``user.id`` for *telegram_id* or ``None`` if absent.

    Unlike :func:`get_or_create_user`, this helper does **not** create a User
    row. Call sites that want the "unknown user → tell them to /start"
    behavior (e.g. ``/note`` subcommands) use this so that arbitrary
    command traffic can't provision accounts as a side-effect.
    """
    result = await session.execute(
        sa.select(User.id).where(User.telegram_id == telegram_id)
    )
    return result.scalar_one_or_none()


async def get_or_create_user(session: AsyncSession, telegram_id: int) -> User:
    """Return the User row for *telegram_id*, creating it if absent.

    Updates ``last_seen_at`` on every call and, for fresh rows, provisions a
    LiteLLM virtual key so subsequent LLM calls can be attributed to this
    user (docs/ops/USAGE_TRACKING_PLAN.md Gate 1). Provisioning failures
    degrade gracefully: the row is still created, columns stay NULL, and
    callers fall back to master key on first LLM use.
    """
    result = await session.execute(sa.select(User).where(User.telegram_id == telegram_id))
    user = result.scalar_one_or_none()
    if user is None:
        user = User(telegram_id=telegram_id)
        session.add(user)
        await session.flush()  # assign user.id before tenancy call
        await _provision_llm_key(user)
    else:
        user.last_seen_at = datetime.now(timezone.utc)
        if user.litellm_virtual_key_id is None:
            # Backfill path for existing users predating the tenancy column.
            await _provision_llm_key(user)
    await session.commit()
    return user


async def _provision_llm_key(user: User) -> None:
    """Attempt to provision a LiteLLM virtual key for *user*; swallow failures.

    Separated so tests can monkeypatch it cleanly and so a network hiccup
    never blocks user onboarding. If provisioning fails, the User row stays
    with NULL ``litellm_virtual_key_id`` and callers route via master key.
    """
    try:
        from kycai.llm.tenancy import ensure_user_key  # local import: avoid cycle
    except ImportError:  # pragma: no cover — should never happen in prod
        return
    try:
        await ensure_user_key(user)
    except Exception as exc:
        log.warning(
            "provision_llm_key.failed user_uuid=%s telegram_id=%s error=%s",
            user.id,
            user.telegram_id,
            exc,
        )


async def get_profile(session: AsyncSession, user_id: uuid.UUID) -> UserProfile | None:
    result = await session.execute(sa.select(UserProfile).where(UserProfile.user_id == user_id))
    return result.scalar_one_or_none()


async def upsert_profile(
    session: AsyncSession,
    user_id: uuid.UUID,
    data: dict[str, Any],
) -> UserProfile:
    """Insert or update a UserProfile row for *user_id* with the given fields."""
    result = await session.execute(sa.select(UserProfile).where(UserProfile.user_id == user_id))
    profile = result.scalar_one_or_none()
    if profile is None:
        profile = UserProfile(user_id=user_id, **data)
        session.add(profile)
    else:
        for k, v in data.items():
            setattr(profile, k, v)
    await session.commit()
    return profile


async def set_onboarding_complete(
    session: AsyncSession,
    user_id: uuid.UUID,
    complete: bool,
) -> None:
    await session.execute(
        sa.update(UserProfile)
        .where(UserProfile.user_id == user_id)
        .values(onboarding_complete=complete)
    )
    await session.commit()


async def get_or_create_settings(
    session: AsyncSession,
    user_id: uuid.UUID,
) -> UserSettings:
    result = await session.execute(sa.select(UserSettings).where(UserSettings.user_id == user_id))
    settings = result.scalar_one_or_none()
    if settings is None:
        settings = UserSettings(user_id=user_id)
        session.add(settings)
        await session.commit()
    return settings
