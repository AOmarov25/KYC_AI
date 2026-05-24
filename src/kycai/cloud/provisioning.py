"""Per-user Nextcloud provisioning + user-context client factory.

Two functions matter externally:

* :func:`ensure_provisioned` — idempotent: looks up the user row,
  provisions a Nextcloud account if the tier qualifies and we don't
  have one yet, persists the encrypted password. Returns the user
  context the caller needs (``userid`` + decrypted password) so it
  can hand-build a :class:`NextcloudClient`.
* :func:`get_user_client` — convenience wrapper that calls
  :func:`ensure_provisioned` and then constructs the client.

Both are async, both touch the DB. The DB session is supplied by the
caller so we play nicely with whatever request scope the handler is
already using.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from kycai.cloud.nextcloud import (
    CloudError,
    CloudUnavailable,
    NextcloudClient,
    _generate_password,
    _userid_for,
)
from kycai.config.plans import PLANS
from kycai.config.settings import Settings
from kycai.crypto.tokens import decrypt_token, encrypt_token
from kycai.db.models import User

log = structlog.get_logger(__name__)


# Tiers that get cloud storage. Mirrored in the system-prompt nudge so
# the LLM doesn't suggest cloud_* tools to free/pro users; the
# executors enforce the gate authoritatively.
ELIGIBLE_TIERS: frozenset[str] = frozenset({"enterprise", "admin"})


class CloudIneligible(CloudError):
    """The user's plan does not include cloud storage."""


def is_eligible(plan: str) -> bool:
    """Check whether *plan* gets a Nextcloud account.

    The :data:`ELIGIBLE_TIERS` set is the source of truth. The PLANS
    table is consulted only as a sanity check that the tier exists at
    all — unknown tiers are never granted cloud regardless.
    """
    return plan in ELIGIBLE_TIERS and plan in PLANS


async def ensure_provisioned(
    *,
    session: AsyncSession,
    user: User,
    plan: str,
    settings: Settings,
) -> tuple[str, str] | None:
    """Provision *user* on Nextcloud if eligible and not yet provisioned.

    Returns ``(userid, plaintext_password)`` on success — the caller
    should pass these straight into :class:`NextcloudClient` and not
    persist the plaintext anywhere else. Returns ``None`` when the
    plan is not eligible so the handler can short-circuit with a
    "upgrade your plan" message.

    Raises :class:`CloudUnavailable` when the admin credentials are
    not configured (feature disabled at the deployment level) and
    :class:`CloudError` on any provisioning RPC failure.
    """
    if not is_eligible(plan):
        return None

    if not settings.nextcloud_admin_password or not settings.nextcloud_admin_user:
        raise CloudUnavailable(
            "nextcloud admin credentials are not configured"
        )
    if not settings.token_encryption_key:
        raise CloudUnavailable("token_encryption_key is not configured")

    enc_key = settings.token_encryption_key.encode()

    # Already provisioned? Decrypt and return.
    if (
        user.nextcloud_username
        and user.nextcloud_password_enc
        and user.nextcloud_provisioned_at
    ):
        plaintext = decrypt_token(
            user.nextcloud_password_enc.encode(), enc_key
        )
        return user.nextcloud_username, plaintext

    # Otherwise, provision. The userid is deterministic from tg id; the
    # password is fresh on every (re)provisioning attempt.
    userid = _userid_for(user.telegram_id)
    password = _generate_password()

    admin = NextcloudClient(
        base_url=settings.nextcloud_url,
        username=settings.nextcloud_admin_user,
        password=settings.nextcloud_admin_password,
    )

    quota = settings.nextcloud_default_quota_bytes
    try:
        await admin.create_user(
            userid=userid,
            password=password,
            quota_bytes=quota,
            display_name=f"tg:{user.telegram_id}",
        )
        # If create_user said "user exists" the password we just
        # generated is wrong — force-set it. set_user_password is
        # idempotent and cheap.
        await admin.set_user_password(userid=userid, password=password)
        await admin.set_user_quota(userid=userid, quota_bytes=quota)
    except CloudError:
        log.warning(
            "cloud.provisioning.failed",
            tid=user.telegram_id,
            userid=userid,
        )
        raise

    user.nextcloud_username = userid
    user.nextcloud_password_enc = encrypt_token(password, enc_key).decode()
    user.nextcloud_quota_bytes = quota
    user.nextcloud_provisioned_at = datetime.now(UTC)
    await session.commit()

    # Wipe Nextcloud's default skeleton files (Documents/, Photos/,
    # Manual.pdf, …) so the fresh account starts genuinely empty.
    # Best-effort: a failure here doesn't undo provisioning, the bot
    # will just be a tiny bit cluttered for that user.
    try:
        user_client = NextcloudClient(
            base_url=settings.nextcloud_url,
            username=userid,
            password=password,
        )
        deleted = await user_client.clean_root()
        if deleted:
            log.info(
                "cloud.provisioning.cleaned_skeleton",
                tid=user.telegram_id,
                userid=userid,
                deleted=deleted,
            )
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "cloud.provisioning.clean_skeleton_failed",
            tid=user.telegram_id,
            error=str(exc),
        )

    log.info(
        "cloud.provisioning.ok",
        tid=user.telegram_id,
        userid=userid,
        quota_bytes=quota,
    )
    return userid, password


async def get_user_client(
    *,
    session: AsyncSession,
    user: User,
    plan: str,
    settings: Settings,
) -> NextcloudClient | None:
    """Provision-on-demand and return a user-scoped Nextcloud client.

    ``None`` when the plan isn't eligible. Raises on configuration
    or RPC failures so callers can return a structured error to the
    LLM / user.
    """
    creds = await ensure_provisioned(
        session=session, user=user, plan=plan, settings=settings
    )
    if creds is None:
        return None
    userid, password = creds
    return NextcloudClient(
        base_url=settings.nextcloud_url,
        username=userid,
        password=password,
    )


__all__ = [
    "CloudIneligible",
    "ELIGIBLE_TIERS",
    "ensure_provisioned",
    "get_user_client",
    "is_eligible",
]
