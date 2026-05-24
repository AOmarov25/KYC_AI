"""Plan configuration (free / pro).

Defined as plain Python dicts so no PyYAML dependency is needed.
"""

from __future__ import annotations

from typing import Any

# ── plan definitions ──────────────────────────────────────────────────────────

PLANS: dict[str, dict[str, Any]] = {
    "free": {
        "rpd": 5,
        "rpm": 10,
        "tpd": 50_000,
        "can_use_coder": False,
        "research_per_month": 0,  # 0 = feature disabled
        "chats_max": 10,
        "projects_max": 3,
        "voice": False,
        "sandbox": False,
        "sandbox_exec_per_day": 0,
        "rag": False,
        "max_history_messages": 20,
        "vault": {
            "crud": True,
            "rag": False,
            "max_notes": 50,
            "max_note_size_kb": 64,
            "note_ops_per_day": 100,
            "retention_days": 30,
            "revisions_limit": 5,
        },
        # Phase 11A — Public API rate limits (separate counters from Telegram).
        # None = unlimited (enterprise only).
        "vault_api": {
            "rpm": 60,
            "rpm_burst": 10,
            "rpd": 1_000,
            "tpd": 100_000,
        },
    },
    "pro": {
        "rpd": 0,  # unlimited
        "rpm": 60,
        "tpd": 500_000,
        "can_use_coder": True,
        "research_per_month": 10,  # monthly cap
        "chats_max": 50,
        "projects_max": 20,
        "voice": True,
        "sandbox": True,
        "sandbox_exec_per_day": 100,
        "rag": True,
        "max_history_messages": 50,
        "vault": {
            "crud": True,
            "rag": True,
            "max_notes": 2000,
            "max_note_size_kb": 256,
            "note_ops_per_day": 5000,
            "retention_days": 30,
            "revisions_limit": 50,
        },
        "vault_api": {
            "rpm": 600,
            "rpm_burst": 60,
            "rpd": 20_000,
            "tpd": 2_000_000,
        },
    },
    "zeroclaw": {
        "rpd": 0,  # unlimited (handled by ZeroClaw container)
        "rpm": 0,  # unlimited
        "tpd": 0,  # unlimited
        "can_use_coder": True,
        "research_per_month": 50,  # monthly cap
        "chats_max": 100,
        "projects_max": 50,
        "voice": True,
        "sandbox": True,
        "sandbox_exec_per_day": 500,
        "rag": True,
        "max_history_messages": 100,
        "vault": {
            "crud": True,
            "rag": True,
            "max_notes": 5000,
            "max_note_size_kb": 512,
            "note_ops_per_day": 20000,
            "retention_days": 30,
            "revisions_limit": 100,
        },
        "vault_api": {
            "rpm": 6_000,
            "rpm_burst": 300,
            "rpd": 200_000,
            "tpd": 20_000_000,
        },
    },
    "enterprise": {
        "rpd": 0,  # unlimited
        "rpm": 0,  # unlimited
        "tpd": 0,  # unlimited
        "can_use_coder": True,
        "research_per_month": -1,  # -1 = unlimited
        "chats_max": 100,
        "projects_max": 50,
        "voice": True,
        "sandbox": True,
        "sandbox_exec_per_day": -1,
        "rag": True,
        "max_history_messages": 500,
        "vault": {
            "crud": True,
            "rag": True,
            # -1 = effectively unlimited; operational soft-cap alert fires at
            # 10 000 notes (handled in ops dashboards, not enforced here).
            "max_notes": -1,
            "max_note_size_kb": -1,
            "note_ops_per_day": -1,
            "retention_days": 90,
            # -1 = unlimited; soft operational cap of 10 000 surfaced via the
            # Phase 10 alert RevisionsExplosion, not enforced in pruning here.
            "revisions_limit": -1,
        },
        "vault_api": {
            "rpm": None,
            "rpm_burst": None,
            "rpd": None,
            "tpd": None,
        },
    },
    # ``admin`` is the plan carried by ADMIN_TELEGRAM_IDS (see Phase-C0
    # admin sync job + migration 0014_user_plan_add_tiers). Without an
    # explicit entry here, get_plan("admin") fell through DEFAULT_PLAN to
    # the free row — capping admins at rpd=5 — which is how two live
    # operators ended up rate-limited on their own bot. Admin inherits
    # enterprise's uncapped caps.
    "admin": {
        "rpd": 0,
        "rpm": 0,
        "tpd": 0,
        "can_use_coder": True,
        "research_per_month": -1,  # -1 = unlimited
        "chats_max": -1,
        "projects_max": -1,
        "voice": True,
        "sandbox": True,
        "sandbox_exec_per_day": -1,
        "rag": True,
        "max_history_messages": 500,
        "vault": {
            "crud": True,
            "rag": True,
            "max_notes": -1,
            "max_note_size_kb": -1,
            "note_ops_per_day": -1,
            "retention_days": 90,
            "revisions_limit": -1,
        },
        "vault_api": {
            "rpm": None,
            "rpm_burst": None,
            "rpd": None,
            "tpd": None,
        },
    },
}

DEFAULT_PLAN: str = "free"

# Phase B.3 — per-tier cloud (OpenRouter) budget caps. Used by the
# cloud-routing scorer + post-call budget tracker. Values are in USD.
# Free tier has zero cap → cloud never picked. Enterprise cap is a
# soft ceiling (requests beyond cap downgrade to local, don't fail).
TIER_CLOUD_MATRIX: dict[str, dict[str, Any]] = {
    "free": {
        "cloud_enabled": False,
        "daily_cap_usd": 0.00,
        "monthly_cap_usd": 0.00,
        "cloud_tiers": (),
    },
    "pro": {
        "cloud_enabled": True,
        "daily_cap_usd": 0.20,
        "monthly_cap_usd": 6.00,
        "cloud_tiers": ("free",),  # T0 only
    },
    # NOTE: "zeroclaw" is the database plan name; the user-facing brand
    # for this tier is MAX. "max" alias resolves to the same row.
    "zeroclaw": {
        "cloud_enabled": True,
        "daily_cap_usd": 0.40,
        "monthly_cap_usd": 12.00,
        "cloud_tiers": ("free", "cheap", "mid"),  # T0 + T1 + T2
    },
    "enterprise": {
        "cloud_enabled": True,
        "daily_cap_usd": 1.00,
        "monthly_cap_usd": 30.00,
        "cloud_tiers": ("free", "cheap", "mid", "expensive"),  # T0+T1+T2+T3
    },
    # Admin carries the same cloud posture as the Stage 5 canary:
    # enabled, but tightly capped so a runaway admin session can't
    # blow the monthly OpenRouter budget. Premium (T4 /opus) is the
    # admin-only differentiator over enterprise.
    "admin": {
        "cloud_enabled": True,
        "daily_cap_usd": 1.00,
        "monthly_cap_usd": 30.00,
        "cloud_tiers": ("free", "cheap", "mid", "expensive", "premium"),
    },
}


# Cascade-tier ladder: maps cascade-tier name → list of model-categories
# allowed at that tier. Used by clouds_for_plan() consumers to decide
# which `or-*` aliases a plan can route to. Aliases themselves are still
# gated by ModelProfile.requires_tier (the plan-ladder name).
CASCADE_TIERS: tuple[str, ...] = (
    "free",       # T0 — or-free-* aliases (zero-cost)
    "cheap",      # T1 — or-deepseek, or-glm-air, or-mistral-small, etc.
    "mid",        # T2 — or-glm-46, or-mimo, or-kimi-k2, or-qwen-max
    "expensive",  # T3 — or-haiku-45, or-gemini-pro, or-gpt5, or-sonnet-4
    "premium",    # T4 — or-opus-45 (manual /opus only)
)


def clouds_for_plan(plan_or_tier: str) -> tuple[str, ...]:
    """Return the cascade tiers a plan is allowed to route to.

    Accepts plan-ladder names (``pro``/``zeroclaw``/``enterprise``/``admin``)
    or rate-limit-tier names (``api_100``); unknown values collapse to
    ``free`` (empty tuple = no cloud) per fail-closed semantics.
    """
    row = TIER_CLOUD_MATRIX.get(_resolve_cloud_tier(plan_or_tier))
    if row is None:
        return ()
    return tuple(row.get("cloud_tiers", ()))


# The router hook's TIER_MATRIX uses a rate-limit naming scheme
# ("free"/"chat_30"/"chat_50"/"api_100") while TIER_CLOUD_MATRIX above
# uses a plan-ladder naming scheme ("free"/"pro"/"zeroclaw"/"enterprise").
# The hook passes the virtual-key tier through to both gates — this map
# translates the rate-limit names to the plan-ladder names so Stage 5
# cloud-promotion sees the matching row instead of silently falling
# through to free and blocking every cloud call.
_RATE_TIER_TO_PLAN_TIER: dict[str, str] = {
    "free": "free",
    "chat_30": "pro",
    "chat_50": "pro",
    "api_100": "enterprise",
}


def _resolve_cloud_tier(plan_or_tier: str) -> str:
    """Return the TIER_CLOUD_MATRIX key for a plan/tier value from any
    of the scheme aliases in use (rate-limit tier, plan ladder).

    Unknown values collapse to ``"free"`` — the zero-cap row — so the
    caller fails closed rather than falling back to a permissive default.
    """
    if plan_or_tier in TIER_CLOUD_MATRIX:
        return plan_or_tier
    return _RATE_TIER_TO_PLAN_TIER.get(plan_or_tier, "free")


def get_cloud_budget_caps(plan: str) -> tuple[float, float]:
    """Return ``(daily_cap_usd, monthly_cap_usd)`` for *plan*.

    Accepts either a plan-ladder name (``pro``/``zeroclaw``/``enterprise``)
    or a rate-limit-tier name (``chat_30``/``chat_50``/``api_100``) —
    the two naming schemes are translated into the cloud matrix's
    plan-ladder axis. Unknown values fall back to the ``free`` row
    (zero caps, closed-fail). The scorer treats a zero remaining budget
    as "no cloud allowed", so this is the right default for a mis-tagged
    user.
    """
    row = TIER_CLOUD_MATRIX[_resolve_cloud_tier(plan)]
    return float(row["daily_cap_usd"]), float(row["monthly_cap_usd"])


def cloud_enabled_for_plan(plan: str) -> bool:
    """True iff *plan* is allowed to promote to cloud aliases.

    Accepts both plan-ladder and rate-limit-tier names, the same way
    :func:`get_cloud_budget_caps` does.
    """
    return bool(TIER_CLOUD_MATRIX[_resolve_cloud_tier(plan)].get("cloud_enabled", False))


# ── Phase E.18 — per-tier daily tool-call quotas ──────────────────────────────
# Distinct from the rate-limit / TPD / cloud-budget matrices: this caps the
# *count* of search / fetch / admin tool invocations per user per day. Keyed
# in Redis under ``quota:<tool>:<tid>``. ``-1`` means unlimited (skip check),
# ``0`` means feature disabled. Free tier defaults match the global env-var
# fallbacks in :class:`Settings` so unauthenticated / mis-tagged callers
# fail closed at the same level as a vanilla free user.
TOOLS_QUOTA_MATRIX: dict[str, dict[str, int]] = {
    # Phase G.2 — added ``ocr`` and ``voice`` quota classes for the
    # PaddleOCR-VL / faster-whisper services landed in Phase G.1.
    # Free tier is generous enough for casual evaluation but caps to
    # discourage abuse of the GPU-bound vision/ASR pipelines; paid
    # tiers scale up; enterprise / admin are unlimited (-1) like
    # search/fetch.
    "free":       {"search": 50,    "fetch": 75,    "admin": 50,  "ocr": 10,   "voice": 5},
    "pro":        {"search": 500,   "fetch": 750,   "admin": 200, "ocr": 200,  "voice": 100},
    "zeroclaw":   {"search": 2000,  "fetch": 3000,  "admin": 500, "ocr": 1000, "voice": 500},
    "enterprise": {"search": -1,    "fetch": -1,    "admin": -1,  "ocr": -1,   "voice": -1},
    "admin":      {"search": -1,    "fetch": -1,    "admin": -1,  "ocr": -1,   "voice": -1},
}


def get_tool_quota(plan: str, tool: str) -> int:
    """Return the daily cap for *tool* at *plan*.

    Accepts plan-ladder (``free``/``pro``/``zeroclaw``/``enterprise``/``admin``)
    or rate-limit-tier (``free``/``chat_30``/``chat_50``/``api_100``) names —
    translated through :func:`_resolve_cloud_tier`. Unknown plans fall back to
    the ``free`` row.

    Returns:
      * ``-1`` — unlimited (caller must short-circuit the check)
      * ``0``  — feature disabled
      * ``>0`` — hard daily cap
    """
    resolved = _resolve_cloud_tier(plan)
    row = TOOLS_QUOTA_MATRIX.get(resolved, TOOLS_QUOTA_MATRIX["free"])
    return int(row.get(tool, 0))

# ── Phase 7C auto-routing tier mapping ────────────────────────────────────────
# KycAI plans map onto the AutoRouterHook TIER_MATRIX tiers. The LiteLLM
# virtual key's metadata.tier is the authoritative source for the router
# hook; this mapping is only a view surface (e.g. /status in the Telegram
# bot) so the user sees which categories their plan grants.
PLAN_TO_TIER: dict[str, str] = {
    "free": "free",
    "pro": "chat_50",
    "zeroclaw": "api_100",
    "enterprise": "api_100",
    # Admin sees every model category in /status and matches
    # enterprise's rate-limit virtual-key tier.
    "admin": "api_100",
}

# Human-readable labels for categories shown in /status.
CATEGORY_LABELS_RU: dict[str, str] = {
    "chat": "💬 chat",
    "reasoning": "🧠 reasoning",
    "code": "💻 coder",
    "embedding": "🔗 embed",
}


def get_plan(name: str) -> dict[str, Any]:
    """Return plan config for *name*; falls back to DEFAULT_PLAN."""
    return PLANS.get(name, PLANS[DEFAULT_PLAN])


def plan_to_tier(plan: str) -> str:
    """Map a kycai plan to the AutoRouterHook tier name."""
    return PLAN_TO_TIER.get(plan, "free")


# ── Obsidian vault limits (Phase 8A) ──────────────────────────────────────────
# Per-plan vault limits live inside PLANS[<plan>]["vault"]; these helpers give
# the repository/handler code a stable surface without having to reach into
# the nested dict structure.


def get_vault_feature(plan: str, feature: str) -> bool:
    """Return whether *plan* has the named vault boolean feature.

    Currently: "crud" (CRUD allowed) and "rag" (semantic search; Phase 8B).
    Unknown plans fall back to DEFAULT_PLAN.
    """
    cfg = PLANS.get(plan, PLANS[DEFAULT_PLAN])
    vault: dict[str, Any] = cfg.get("vault", {})
    return bool(vault.get(feature, False))


def get_vault_limit(plan: str, limit: str) -> int:
    """Return the numeric vault limit for *plan*.

    Known limits: "max_notes", "max_note_size_kb", "note_ops_per_day".
    A value of -1 means unlimited and callers must short-circuit the check.
    Unknown plans fall back to DEFAULT_PLAN.
    """
    cfg = PLANS.get(plan, PLANS[DEFAULT_PLAN])
    vault: dict[str, Any] = cfg.get("vault", {})
    return int(vault.get(limit, 0))


def has_sandbox(plan: str) -> bool:
    """Return whether *plan* may use the coder sandbox.

    The sandbox piggybacks on ``can_use_coder``: every tier that gets the
    coder model also gets the sandbox. A dedicated ``sandbox`` key exists
    historically (Phase 5.5 scaffold) and is still honored so individual
    operators can disable sandbox without yanking the coder access.
    """
    cfg = PLANS.get(plan, PLANS[DEFAULT_PLAN])
    return bool(cfg.get("can_use_coder")) and bool(cfg.get("sandbox"))


def get_sandbox_limit(plan: str, limit: str = "sandbox_exec_per_day") -> int:
    """Numeric sandbox limit for *plan*. -1 = unlimited, 0 = denied."""
    cfg = PLANS.get(plan, PLANS[DEFAULT_PLAN])
    return int(cfg.get(limit, 0))


def get_vault_retention_days(plan: str) -> int:
    """Return how long soft-deleted notes linger before hard deletion.

    Used by the Phase 9A retention cleanup job. Unknown plans fall back to
    DEFAULT_PLAN (30 days).
    """
    cfg = PLANS.get(plan, PLANS[DEFAULT_PLAN])
    vault: dict[str, Any] = cfg.get("vault", {})
    return int(vault.get("retention_days", 30))


def get_vault_revisions_limit(plan: str) -> int:
    """Return the per-note revision cap for *plan* (Phase 10C).

    A value of ``-1`` means unlimited — the pruner must short-circuit
    on that value. Unknown plans fall back to DEFAULT_PLAN (5 rev.).
    """
    cfg = PLANS.get(plan, PLANS[DEFAULT_PLAN])
    vault: dict[str, Any] = cfg.get("vault", {})
    return int(vault.get("revisions_limit", 5))


# ── Public API vault rate limits (Phase 11A) ──────────────────────────────────
# These counters are orthogonal to Telegram chat limits: a user can burn their
# chat RPM/TPD quota and still have full vault_api budget (and vice versa).
# ``None`` values mean "unlimited — skip the check" (enterprise tier only).

_VAULT_API_KEYS: tuple[str, ...] = ("rpm", "rpm_burst", "rpd", "tpd")


def get_vault_api_limits(plan: str) -> dict[str, int | None]:
    """Return the ``vault_api`` rate-limit dict for *plan*.

    Keys: ``rpm``, ``rpm_burst``, ``rpd``, ``tpd``. Values are positive
    integers for tiered plans, or ``None`` for enterprise (uncapped).
    Unknown plans fall back to DEFAULT_PLAN (free).
    """
    cfg = PLANS.get(plan, PLANS[DEFAULT_PLAN])
    limits = cfg.get("vault_api")
    if not limits:
        # Safety net: if a plan ever lacks a vault_api section, fall back to free.
        limits = PLANS[DEFAULT_PLAN]["vault_api"]
    # Return a copy keyed to the canonical shape so callers can rely on the keys.
    return {k: limits.get(k) for k in _VAULT_API_KEYS}


def get_research_quota(plan: str) -> int:
    """Monthly cap on ``/research`` sessions for *plan*.

    Values:
      *  ``0``  — feature disabled (free tier).
      * ``-1`` — unlimited (enterprise / admin).
      * ``>0`` — hard monthly cap.

    The Telegram handler enforces the cap via
    :mod:`kycai.research.quotas`; this helper is the single source
    of truth for "how many runs does this user get this month".
    """
    cfg = PLANS.get(plan, PLANS[DEFAULT_PLAN])
    return int(cfg.get("research_per_month", 0))


def has_research(plan: str) -> bool:
    """Quick eligibility flag — True iff the plan has any research
    allowance at all (``research_per_month`` is either > 0 or
    ``-1``)."""
    quota = get_research_quota(plan)
    return quota != 0


def get_chats_max(plan: str) -> int:
    """Cap on simultaneously-live chats for *plan*.

    Values:
      * ``-1`` — unlimited (admin only).
      * ``>0`` — hard cap; soft-deleted chats don't count.

    Free=10, pro=50, enterprise=100, admin unlimited.
    """
    cfg = PLANS.get(plan, PLANS[DEFAULT_PLAN])
    return int(cfg.get("chats_max", 10))


def get_projects_max(plan: str) -> int:
    """Cap on simultaneously-live projects for *plan*. Phase 17.

    Free=3, pro=20, enterprise=50, admin unlimited (-1). Soft-deleted
    projects don't count.
    """
    cfg = PLANS.get(plan, PLANS[DEFAULT_PLAN])
    return int(cfg.get("projects_max", 3))
