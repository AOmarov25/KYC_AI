"""Admin tier sync for cloud routing budget enforcement.

Phase E.7 — Option B per ``/tmp/budget-cap-audit.md``.

The cloud-routing budget gate in ``auto_router_hook.py`` resolves a
caller's tier by reading ``metadata.tier`` from the LiteLLM virtual key.
For admin users to receive the ``"admin"`` cap row in
``TIER_CLOUD_MATRIX`` (the only row with ``"premium"`` cascade-tier
access for /opus), their virtual keys must carry
``metadata.tier="admin"``.

Without this sync, admins fall through ``_RATE_TIER_TO_PLAN_TIER``:
``api_100 → enterprise``, which has the same daily cap ($1) but
denies access to T4 premium models (or-opus-45).

This module patches existing admin virtual keys via LiteLLM's
``/key/update`` admin endpoint. New admin users get the right tier
at provisioning time via ``ensure_user_key`` (separate change in
tenancy.py future commit).

Called from ``main.py`` lifespan after DB init. Failures are logged
but do not block bot startup — the gate falls back to enterprise
caps which are safe.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx
import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from kycai.config.settings import Settings, get_settings
from kycai.crypto.tokens import decrypt_token
from kycai.db.models import User

log = structlog.get_logger(__name__)
ADMIN_TIER_LABEL = "admin"


async def _admin_patch_key(
    *,
    key: str,
    metadata: dict[str, Any],
    settings: Settings,
) -> None:
    """POST /key/update on the LiteLLM admin API.

    Raises on non-2xx so callers can log and continue (fail-open).
    """
    if not settings.litellm_master_key:
        raise RuntimeError(
            "litellm_master_key not configured; cannot sync admin tiers"
        )
    base = settings.litellm_proxy_url.rstrip("/").removesuffix("/v1")
    payload = {"key": key, "metadata": metadata}
    async with httpx.AsyncClient(
        base_url=base,
        headers={"Authorization": f"Bearer {settings.litellm_master_key}"},
        timeout=httpx.Timeout(connect=5.0, read=15.0, write=5.0, pool=5.0),
        trust_env=False,
    ) as client:
        resp = await client.post("/key/update", json=payload)
    if resp.status_code >= 400:
        raise RuntimeError(
            f"/key/update -> {resp.status_code}: {resp.text[:200]}"
        )


async def sync_admin_tiers(
    session_factory: async_sessionmaker,
    *,
    settings: Settings | None = None,
) -> dict[str, int]:
    """Patch ``metadata.tier='admin'`` on every admin user's virtual key.

    Iterates ``settings.admin_telegram_ids`` and patches each provisioned
    key. Returns counts dict for logging:
      - ``patched``: number of keys successfully updated
      - ``missing``: admins with no provisioned virtual key yet
      - ``failed``: keys where /key/update returned an error

    Fail-open: any individual failure is logged and counted; the call
    overall always returns normally.
    """
    s = settings or get_settings()
    counts = {"patched": 0, "missing": 0, "failed": 0}

    if not s.admin_telegram_ids:
        log.info("admin_sync.no_admins_configured")
        return counts

    if not s.token_encryption_key:
        log.warning("admin_sync.no_token_encryption_key")
        return counts

    async with session_factory() as session:
        for tid in s.admin_telegram_ids:
            try:
                result = await session.execute(
                    select(User).where(User.telegram_id == tid)
                )
                user = result.scalar_one_or_none()
                if user is None or not user.litellm_virtual_key_id:
                    counts["missing"] += 1
                    log.debug("admin_sync.no_key", telegram_id=tid)
                    continue

                plain_key = decrypt_token(
                    user.litellm_virtual_key_id.encode(),
                    s.token_encryption_key.encode(),
                    decryption_keys=s.token_keyring,
                )

                metadata = {
                    "telegram_id": user.telegram_id,
                    "user_uuid": str(user.id),
                    "source": "kycai.access.admin_sync",
                    "tier": ADMIN_TIER_LABEL,
                }
                await _admin_patch_key(
                    key=plain_key, metadata=metadata, settings=s
                )
                counts["patched"] += 1
                log.info(
                    "admin_sync.patched",
                    telegram_id=tid,
                    user_uuid=str(user.id),
                )
            except Exception as exc:
                counts["failed"] += 1
                log.warning(
                    "admin_sync.failed",
                    telegram_id=tid,
                    error=str(exc),
                )

    log.info(
        "admin_sync.summary",
        admin_count=len(s.admin_telegram_ids),
        **counts,
    )
    return counts
