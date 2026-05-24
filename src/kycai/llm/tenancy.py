"""LiteLLM tenancy helpers — idempotent team + virtual-key provisioning.

Talks to the LiteLLM admin API at ``settings.litellm_proxy_url`` using the
master key. Adds:
  - ``ensure_team(alias)``     — creates a team once; returns team_id.
  - ``ensure_user_key(user)``  — creates a per-user virtual key once; persists
    the team handle and *encrypted* key on the User row and returns the plain
    key value.

Keys are encrypted at rest via the existing
``kycai.crypto.tokens.encrypt_token`` helper using
``settings.token_encryption_key`` (single-key path — matches how
``secret_store.py`` wires it). Decryption accepts the full keyring for
rotations.

Budgets below are the starting values agreed in the design doc
(docs/ops/USAGE_TRACKING_PLAN.md §2 "Budgets"). Tune them by PATCHing the
team / key rather than editing this file, so DB state stays the source of
truth.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from kycai.config.settings import Settings, get_settings
from kycai.crypto.tokens import decrypt_token, encrypt_token
from kycai.db.models import User

log = logging.getLogger(__name__)


DEFAULT_TEAM_ALIAS = "default"

# Phase 7C: every new virtual key carries a ``tier`` label consumed by
# kycai.routing.auto_router_hook.AutoRouterHook for TIER_MATRIX
# enforcement. New users start on ``free`` and upgrade via billing; existing
# keys are migrated by scripts/migrate_tier_metadata.py.
DEFAULT_USER_TIER = "free"

# Team-level budgets (§2 of USAGE_TRACKING_PLAN.md)
# 2026-04-26 raise: with 14 KB system prompt + tool descriptions + history,
# each agent_loop iteration consumes 15-25k tokens, and a single user turn
# can fan out to 5-6 iterations (initial call + tool_result synthesis +
# follow-up). At 200k tpm a stress-testing operator hit the cap on the 8th
# message in 60s. Raised to 2M tpm team-wide so the per-user 1M cap still
# allows two concurrent power-users without throttling each other.
TEAM_BUDGETS: dict[str, Any] = {
    "max_parallel_requests": 32,
    "tpm_limit": 2_000_000,
    "rpm_limit": 600,
}

# Per-user budgets — plan-aware (2026-04-26).
# Admin bypasses TPM/RPM throttling entirely; enterprise gets the largest
# practical cap; pro/zeroclaw get a comfortable headroom; free stays
# tight as a runaway-loop guardrail.
# LiteLLM convention: ``tpm_limit=0`` / ``rpm_limit=0`` = no limit.
_PLAN_BUDGETS: dict[str, dict[str, Any]] = {
    "admin": {
        # LiteLLM treats 0 as «cap = 0 requests», not unlimited; use
        # a practically-unlimited 100M tpm / 100k rpm / $1000 daily.
        "tpm_limit": 100_000_000,
        "rpm_limit": 100_000,
        "max_budget": 1000.0,
        "budget_duration": "24h",
    },
    "enterprise": {
        "tpm_limit": 5_000_000,
        "rpm_limit": 1_200,
        "max_budget": 50.0,
        "budget_duration": "24h",
    },
    "zeroclaw": {
        "tpm_limit": 2_000_000,
        "rpm_limit": 600,
        "max_budget": 20.0,
        "budget_duration": "24h",
    },
    "pro": {
        "tpm_limit": 1_000_000,
        "rpm_limit": 300,
        "max_budget": 5.0,
        "budget_duration": "24h",
    },
    "free": {
        "tpm_limit": 200_000,
        "rpm_limit": 60,
        "max_budget": 1.0,
        "budget_duration": "24h",
    },
}


def budgets_for_plan(plan: str | None) -> dict[str, Any]:
    """Return the LiteLLM virtual-key budget kwargs for *plan*.

    Unknown / None / empty falls back to ``free`` (closed-default).
    Used by ``ensure_user_key`` at provisioning time and by ops
    scripts that want to refresh limits when a user upgrades.
    """
    return dict(_PLAN_BUDGETS.get((plan or "").lower(), _PLAN_BUDGETS["free"]))


# Default for legacy callers that don't pass a plan — pro tier.
USER_BUDGETS: dict[str, Any] = budgets_for_plan("pro")


class TenancyError(RuntimeError):
    """Raised when LiteLLM admin operations fail non-recoverably."""


async def _admin_post(path: str, payload: dict[str, Any], settings: Settings) -> dict[str, Any]:
    if not settings.litellm_master_key:
        raise TenancyError("LITELLM_MASTER_KEY not configured; cannot provision tenancy")
    base = settings.litellm_proxy_url.rstrip("/").removesuffix("/v1")
    async with httpx.AsyncClient(
        base_url=base,
        headers={"Authorization": f"Bearer {settings.litellm_master_key}"},
        timeout=httpx.Timeout(connect=5.0, read=15.0, write=5.0, pool=5.0),
        trust_env=False,
    ) as client:
        resp = await client.post(path, json=payload)
    if resp.status_code >= 400:
        raise TenancyError(f"LiteLLM admin {path} -> {resp.status_code}: {resp.text[:200]}")
    return resp.json()


async def ensure_team(
    alias: str = DEFAULT_TEAM_ALIAS,
    *,
    settings: Settings | None = None,
) -> str:
    """Idempotently create a LiteLLM team with our default budgets.

    Returns the team_id. The team alias is the stable handle we persist
    on ``User.litellm_team_id``; LiteLLM's ``POST /team/new`` is idempotent
    on ``team_alias`` + master key so repeated calls return the same team.
    """
    s = settings or get_settings()
    payload = {"team_alias": alias, **TEAM_BUDGETS}
    data = await _admin_post("/team/new", payload, s)
    team_id: str | None = data.get("team_id")
    if not team_id:
        raise TenancyError(f"ensure_team({alias!r}): response missing team_id: {data}")
    return team_id


async def ensure_user_key(
    user: User,
    *,
    team_alias: str = DEFAULT_TEAM_ALIAS,
    settings: Settings | None = None,
) -> str:
    """Idempotently provision a virtual key for *user*.

    If ``user.litellm_virtual_key_id`` is already set, decrypt and return it.
    Otherwise:
      1. Ensure the team exists (cheap idempotent POST).
      2. POST /key/generate bound to the team with USER_BUDGETS.
      3. Encrypt the returned key and write both columns on the User instance
         (caller is responsible for committing the session).

    Returns the plain-text virtual key (ready to use as Bearer token).
    """
    s = settings or get_settings()

    if user.litellm_virtual_key_id:
        return decrypt_token(
            user.litellm_virtual_key_id.encode(),
            s.token_encryption_key.encode(),
            decryption_keys=s.token_keyring,
        )

    team_id = await ensure_team(team_alias, settings=s)
    plan_budgets = budgets_for_plan(getattr(user, "plan", None))
    payload: dict[str, Any] = {
        "team_id": team_id,
        "key_alias": f"tg:{user.telegram_id}" if user.telegram_id else f"uid:{user.id}",
        "metadata": {
            "telegram_id": user.telegram_id,
            "user_uuid": str(user.id),
            "source": "kycai.profile.service",
            "tier": DEFAULT_USER_TIER,
        },
        **plan_budgets,
    }
    data = await _admin_post("/key/generate", payload, s)
    key: str | None = data.get("key")
    if not key:
        raise TenancyError(f"ensure_user_key: /key/generate response missing 'key': {data}")

    user.litellm_team_id = team_alias
    user.litellm_virtual_key_id = encrypt_token(key, s.token_encryption_key.encode()).decode()
    log.info(
        "ensure_user_key.provisioned user_uuid=%s telegram_id=%s team=%s",
        user.id,
        user.telegram_id,
        team_alias,
    )
    return key


async def get_user_key(user: User, *, settings: Settings | None = None) -> str | None:
    """Return decrypted virtual key for *user*, or ``None`` if never provisioned.

    Read-only — does NOT call LiteLLM. Use ``ensure_user_key`` if you need to
    create the key when missing.
    """
    if not user.litellm_virtual_key_id:
        return None
    s = settings or get_settings()
    return decrypt_token(
        user.litellm_virtual_key_id.encode(),
        s.token_encryption_key.encode(),
        decryption_keys=s.token_keyring,
    )
