"""Model capability + cost profiles (Phase B.3).

The router scorer consults this registry when ``CLOUD_ROUTING_ENABLED``
is on. It returns profiles for both local and cloud aliases so the
scorer can weigh quality / latency / cost / tier gating uniformly.

Intentionally NOT a dataclass — same Python 3.13 + LiteLLM
importlib-loader gotcha captured in ``auto_router_hook.py`` Rule /
RuleHit classes. Plain class with ``__slots__`` side-steps it.

Costs are per million tokens (USD). They are approximate — the
scorer only uses them to compare models within a tier, and the
post-call hook reads the exact cost from OpenRouter's /generation
endpoint. Update when upstream prices move.
"""

from __future__ import annotations

import os
from typing import Any


TIER_LADDER: tuple[str, ...] = ("free", "pro", "zeroclaw", "enterprise", "admin")


# Phase E.13 — cost penalty applied to cloud profiles in score_model.
# Tunable via env without redeploy.
#   factor 0   → quality-only scoring (pre-Phase-E.13 behaviour)
#   factor 5   → default — moderate cost awareness
#   factor 10  → aggressive cost preference
# Penalty is `cost_per_mtok_in * factor`. Local profiles (cost=0) are
# unaffected. Cloud profiles get penalised by their per-Mtok input
# rate, scaled by the factor — e.g. or-sonnet-4 at $3/Mtok in × 5 =
# -15 from quality_score (92 → 77 effective).
COST_PENALTY_FACTOR: float = float(
    os.environ.get("ROUTER_COST_PENALTY", "5.0")
)


class ModelProfile:
    """One deployable model's capability + cost shape."""

    __slots__ = (
        "alias",
        "category",
        "provider",
        "cost_per_mtok_in",
        "cost_per_mtok_out",
        "p50_latency_ms",
        "quality_score",
        "supports_tools",
        "supports_vision",
        "max_context",
        "requires_tier",
    )

    def __init__(
        self,
        *,
        alias: str,
        category: str,
        provider: str,
        cost_per_mtok_in: float,
        cost_per_mtok_out: float,
        p50_latency_ms: int,
        quality_score: int,
        supports_tools: bool = True,
        supports_vision: bool = False,
        max_context: int = 16000,
        requires_tier: str = "free",
    ) -> None:
        self.alias = alias
        self.category = category
        self.provider = provider
        self.cost_per_mtok_in = cost_per_mtok_in
        self.cost_per_mtok_out = cost_per_mtok_out
        self.p50_latency_ms = p50_latency_ms
        self.quality_score = quality_score
        self.supports_tools = supports_tools
        self.supports_vision = supports_vision
        self.max_context = max_context
        self.requires_tier = requires_tier

    def is_cloud(self) -> bool:
        return self.provider != "local"

    def __repr__(self) -> str:
        return (
            f"ModelProfile(alias={self.alias!r}, category={self.category!r}, "
            f"tier={self.requires_tier!r}, provider={self.provider!r})"
        )


# ── Registry (3 local + 3 cloud) ────────────────────────────────────────────

def get_profile(alias: str) -> "ModelProfile | None":
    """Lookup a registered profile by alias. Returns None if unknown —
    callers treat that as "not a managed model, skip cloud-cost accounting"."""
    for p in MODEL_REGISTRY:
        if p.alias == alias:
            return p
    return None


def is_cloud_alias(alias: str) -> bool:
    """True iff the alias maps to a cloud-tier profile in the registry.

    Used by the post-call cost writer to skip local (vLLM) turns.
    """
    p = get_profile(alias)
    return p is not None and p.is_cloud()


MODEL_REGISTRY: tuple[ModelProfile, ...] = (
    # Local — zero marginal cost. Quality scores calibrated against
    # public LLM-Arena-style benchmarks (ballpark; updated on rebase).
    ModelProfile(
        alias="kus-chat",
        category="chat",
        provider="local",
        cost_per_mtok_in=0.00,
        cost_per_mtok_out=0.00,
        p50_latency_ms=800,
        quality_score=65,
        supports_tools=True,
        max_context=16000,
        requires_tier="free",
    ),
    ModelProfile(
        alias="kus-reasoning",
        category="reasoning",
        provider="local",
        cost_per_mtok_in=0.00,
        cost_per_mtok_out=0.00,
        p50_latency_ms=8000,
        quality_score=78,
        supports_tools=True,
        max_context=262000,
        requires_tier="free",
    ),
    ModelProfile(
        alias="kus-coder",
        category="code",
        provider="local",
        cost_per_mtok_in=0.00,
        cost_per_mtok_out=0.00,
        p50_latency_ms=6000,
        quality_score=75,
        supports_tools=True,
        max_context=131000,
        requires_tier="pro",
    ),
    # Cloud — OpenRouter aliases. Costs as of 2026-04-24 upstream
    # pricing; refresh when OR publishes new tariffs.
    ModelProfile(
        alias="or-deepseek",
        category="reasoning",
        provider="openrouter",
        cost_per_mtok_in=0.27,
        cost_per_mtok_out=1.10,
        p50_latency_ms=2500,
        quality_score=80,
        supports_tools=True,
        max_context=128000,
        requires_tier="pro",
    ),
    ModelProfile(
        alias="or-sonnet-4",
        category="reasoning",
        provider="openrouter",
        cost_per_mtok_in=3.00,
        cost_per_mtok_out=15.00,
        p50_latency_ms=5000,
        quality_score=92,
        supports_tools=True,
        supports_vision=True,
        max_context=200000,
        requires_tier="zeroclaw",
    ),
    ModelProfile(
        alias="or-deepseek-r1",
        category="reasoning",
        provider="openrouter",
        cost_per_mtok_in=0.50,
        cost_per_mtok_out=2.19,
        p50_latency_ms=6000,
        quality_score=86,
        supports_tools=True,
        max_context=163840,
        requires_tier="pro",
    ),
    ModelProfile(
        alias="or-free",
        category="chat",
        provider="openrouter",
        cost_per_mtok_in=0.00,
        cost_per_mtok_out=0.00,
        p50_latency_ms=3000,
        quality_score=55,
        supports_tools=True,
        max_context=128000,
        requires_tier="pro",
    ),
    # ─── Phase E.6 — T0 free-tier additions (PRO+ via cloud_tiers) ───
    ModelProfile(
        alias="or-free-chat",
        category="chat",
        provider="openrouter",
        cost_per_mtok_in=0.00,
        cost_per_mtok_out=0.00,
        p50_latency_ms=2500,
        quality_score=72,
        supports_tools=True,
        max_context=262144,
        requires_tier="pro",
    ),
    ModelProfile(
        alias="or-free-reason",
        category="reasoning",
        provider="openrouter",
        cost_per_mtok_in=0.00,
        cost_per_mtok_out=0.00,
        p50_latency_ms=4500,
        quality_score=74,
        supports_tools=True,
        max_context=131072,
        requires_tier="pro",
    ),
    ModelProfile(
        alias="or-free-coder",
        category="code",
        provider="openrouter",
        cost_per_mtok_in=0.00,
        cost_per_mtok_out=0.00,
        p50_latency_ms=3500,
        quality_score=76,
        supports_tools=True,
        max_context=262000,
        requires_tier="pro",
    ),
    ModelProfile(
        alias="or-free-bigchat",
        category="chat",
        provider="openrouter",
        cost_per_mtok_in=0.00,
        cost_per_mtok_out=0.00,
        p50_latency_ms=2000,
        quality_score=70,
        supports_tools=True,
        max_context=131072,
        requires_tier="pro",
    ),
    # ─── Phase E.6 — T1 cheap-tier additions (zeroclaw+) ──────────────
    ModelProfile(
        alias="or-glm-air",
        category="reasoning",
        provider="openrouter",
        cost_per_mtok_in=0.13,
        cost_per_mtok_out=0.85,
        p50_latency_ms=4000,
        quality_score=76,
        supports_tools=True,
        max_context=131072,
        requires_tier="zeroclaw",
    ),
    ModelProfile(
        alias="or-qwen-coder-flash",
        category="code",
        provider="openrouter",
        cost_per_mtok_in=0.20,
        cost_per_mtok_out=0.98,
        p50_latency_ms=3000,
        quality_score=78,
        supports_tools=True,
        max_context=1000000,
        requires_tier="zeroclaw",
    ),
    ModelProfile(
        alias="or-mistral-small",
        category="chat",
        provider="openrouter",
        cost_per_mtok_in=0.075,
        cost_per_mtok_out=0.20,
        p50_latency_ms=1800,
        quality_score=70,
        supports_tools=True,
        supports_vision=True,
        max_context=128000,
        requires_tier="zeroclaw",
    ),
    ModelProfile(
        alias="or-grok-fast",
        category="reasoning",
        provider="openrouter",
        cost_per_mtok_in=0.20,
        cost_per_mtok_out=0.50,
        p50_latency_ms=1800,
        quality_score=78,
        supports_tools=True,
        supports_vision=True,
        max_context=2000000,
        requires_tier="zeroclaw",
    ),
    # ─── Phase E.6 — T2 mid-tier additions (enterprise+) ──────────────
    ModelProfile(
        alias="or-glm-46",
        category="reasoning",
        provider="openrouter",
        cost_per_mtok_in=0.39,
        cost_per_mtok_out=1.74,
        p50_latency_ms=5000,
        quality_score=87,
        supports_tools=True,
        max_context=204800,
        requires_tier="enterprise",
    ),
    ModelProfile(
        alias="or-mimo",
        category="code",
        provider="openrouter",
        cost_per_mtok_in=0.40,
        cost_per_mtok_out=2.00,
        p50_latency_ms=5500,
        quality_score=88,
        supports_tools=True,
        supports_vision=True,
        max_context=1048576,
        requires_tier="enterprise",
    ),
    ModelProfile(
        alias="or-kimi-k2",
        category="reasoning",
        provider="openrouter",
        cost_per_mtok_in=0.40,
        cost_per_mtok_out=2.00,
        p50_latency_ms=4500,
        quality_score=85,
        supports_tools=True,
        max_context=262144,
        requires_tier="enterprise",
    ),
    ModelProfile(
        alias="or-qwen-max",
        category="chat",
        provider="openrouter",
        cost_per_mtok_in=0.78,
        cost_per_mtok_out=3.90,
        p50_latency_ms=5000,
        quality_score=85,
        supports_tools=True,
        max_context=262144,
        requires_tier="enterprise",
    ),
    # ─── Phase E.6 — T3 expensive (enterprise+budget cap) ─────────────
    # NOTE: or-sonnet-4 (claude-sonnet-4.6) already in registry above —
    # kept as-is (operator confirmed 4.6 IS in OR catalog).
    ModelProfile(
        alias="or-haiku-45",
        category="chat",
        provider="openrouter",
        cost_per_mtok_in=1.00,
        cost_per_mtok_out=5.00,
        p50_latency_ms=2200,
        quality_score=86,
        supports_tools=True,
        supports_vision=True,
        max_context=200000,
        requires_tier="enterprise",
    ),
    ModelProfile(
        alias="or-gemini-pro",
        category="reasoning",
        provider="openrouter",
        cost_per_mtok_in=1.25,
        cost_per_mtok_out=10.00,
        p50_latency_ms=3500,
        quality_score=90,
        supports_tools=True,
        supports_vision=True,
        max_context=1048576,
        requires_tier="enterprise",
    ),
    ModelProfile(
        alias="or-gpt5",
        category="reasoning",
        provider="openrouter",
        cost_per_mtok_in=1.25,
        cost_per_mtok_out=10.00,
        p50_latency_ms=4500,
        quality_score=92,
        supports_tools=True,
        supports_vision=True,
        max_context=400000,
        requires_tier="enterprise",
    ),
    # ─── Phase E.6 — T4 premium (admin /opus only) ────────────────────
    # NOT in MODEL_REGISTRY — see Phase E.11.2 for rationale.
    # `or-opus-45` alias remains registered in litellm-config.yaml so it
    # is callable directly via `model="or-opus-45"`. Removed from this
    # registry so the auto-routing scorer can never pick it (cost
    # $5/$25 per Mtok = ~$0.25 per typical 30k/4k turn = exhausts $1
    # admin daily cap in 4 turns). Manual /opus Telegram command can
    # bypass the scorer and call the alias directly.
)


# ── Helpers ────────────────────────────────────────────────────────────────


def tier_allows(required_tier: str, user_tier: str) -> bool:
    """Return True iff *user_tier* grants access to a *required_tier* model.

    Unknown tiers on either side collapse to the weakest position (index
    0 / free) so the gate fails closed for garbled metadata rather than
    granting unintended access.
    """
    try:
        u = TIER_LADDER.index(user_tier)
    except ValueError:
        u = 0
    try:
        r = TIER_LADDER.index(required_tier)
    except ValueError:
        r = 0
    return u >= r


def estimate_turn_cost(profile: ModelProfile, *, prompt_tokens: int = 500, completion_tokens: int = 500) -> float:
    """Rough USD cost estimate for scoring purposes. The post-call hook
    reads the exact cost from OR's /generation endpoint."""
    return (
        prompt_tokens * profile.cost_per_mtok_in
        + completion_tokens * profile.cost_per_mtok_out
    ) / 1_000_000


def score_model(
    profile: ModelProfile,
    *,
    category: str,
    user_tier: str,
    budget_remaining_usd: float,
    prompt_tokens: int = 500,
    completion_tokens: int = 500,
) -> int:
    """0-100 score; higher is better. Returns 0 for hard disqualifiers
    (wrong category, tier gate, insufficient budget).
    """
    if profile.category != category:
        return 0
    if not tier_allows(profile.requires_tier, user_tier):
        return 0
    est_cost = estimate_turn_cost(
        profile,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
    )
    # Free models never exceed budget; paid models do.
    if est_cost > max(0.0, budget_remaining_usd):
        return 0
    score = profile.quality_score
    # Strong local preference — dollars saved beat small quality gains.
    # Per-category bonus calibrated post Phase E.11 traffic analysis:
    #   chat (+30): trivial queries should never escalate to cloud —
    #               local handles "Привет / how are you" indistinguishably,
    #               cloud chat aliases (or-haiku-45 $5/Mtok out) would
    #               otherwise outscore kus-chat for admins.
    #   reasoning (+15): keep moderate so cloud reasoning aliases
    #               (or-glm-46 / or-sonnet-4 / or-gpt5) can still
    #               outscore local on hard queries — this is the
    #               primary value prop of hybrid mode.
    #   code (+15): kus-coder is competitive with or-qwen-coder-flash /
    #               or-mimo on most coding turns; cloud only wins on
    #               truly large/complex tasks where its quality margin
    #               beats the bonus.
    if not profile.is_cloud():
        score += 30 if profile.category == "chat" else 15
    # Latency penalty for very slow models (>5s p50).
    if profile.p50_latency_ms > 5000:
        score -= 5
    # Phase E.13 — cost penalty for cloud profiles. Scales with the
    # per-Mtok input rate so expensive cloud tiers lose ground to
    # cheaper alternatives within the same category. Free cloud
    # variants (cost_per_mtok_in == 0.0) are unaffected. Local
    # profiles are also unaffected because is_cloud() is False above.
    if profile.is_cloud() and COST_PENALTY_FACTOR > 0.0:
        score -= int(profile.cost_per_mtok_in * COST_PENALTY_FACTOR)
    return max(0, score)


def pick_cloud_aware_model(
    *,
    category: str,
    user_tier: str,
    budget_remaining_usd: float,
    prompt_tokens: int = 500,
    completion_tokens: int = 500,
) -> ModelProfile | None:
    """Return the highest-scoring profile for this context, or None if
    nothing qualifies. None means the caller should fall through to
    the existing local-only routing path (no cloud decision made).
    """
    scored: list[tuple[int, ModelProfile]] = []
    for profile in MODEL_REGISTRY:
        s = score_model(
            profile,
            category=category,
            user_tier=user_tier,
            budget_remaining_usd=budget_remaining_usd,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )
        if s > 0:
            scored.append((s, profile))
    if not scored:
        return None
    scored.sort(key=lambda x: -x[0])
    return scored[0][1]
