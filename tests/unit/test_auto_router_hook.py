"""Unit tests for kycai.routing.auto_router_hook — Phase 7C."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kycai.routing.auto_router_hook import (
    AutoRouterHook,
    CATEGORY_TO_ALIAS,
    DOWNGRADE_CHAIN,
    TIER_MATRIX,
    enforce_tier,
)


# === Tier enforcement (pure function) ===


def test_enforce_tier_free_chat_allowed():
    assert enforce_tier("chat", "free") == ("chat", False)


def test_enforce_tier_free_code_downgrades_to_chat():
    assert enforce_tier("code", "free") == ("chat", True)


def test_enforce_tier_free_reasoning_downgrades_to_chat():
    assert enforce_tier("reasoning", "free") == ("chat", True)


def test_enforce_tier_chat_30_code_downgrades_to_reasoning():
    assert enforce_tier("code", "chat_30") == ("reasoning", True)


def test_enforce_tier_chat_30_reasoning_allowed():
    assert enforce_tier("reasoning", "chat_30") == ("reasoning", False)


def test_enforce_tier_chat_50_code_allowed():
    assert enforce_tier("code", "chat_50") == ("code", False)


def test_enforce_tier_api_100_all_categories_allowed():
    for category in ["chat", "reasoning", "code", "embedding"]:
        assert enforce_tier(category, "api_100") == (category, False)


def test_enforce_tier_unknown_tier_collapses_to_free():
    # Unknown tier → free rules → code downgrades all the way to chat
    assert enforce_tier("code", "enterprise_xxx") == ("chat", True)


def test_enforce_tier_embedding_on_free_falls_back_to_default():
    # embedding not in DOWNGRADE_CHAIN → index lookup fails → start from
    # head of chain → chat (free's only allowed) wins.
    final, downgraded = enforce_tier("embedding", "free")
    assert final == "chat"
    assert downgraded is True


# === Invariants ===


def test_category_to_alias_keys_match_downgrade_chain_plus_embedding():
    assert set(CATEGORY_TO_ALIAS) == set(DOWNGRADE_CHAIN) | {"embedding"}


def test_every_tier_default_is_in_its_allowed_set():
    for name, cfg in TIER_MATRIX.items():
        assert cfg["default"] in cfg["allowed"], (
            f"tier {name!r} default {cfg['default']!r} not in allowed {cfg['allowed']}"
        )


# === Hook behavior (router service mocked) ===


@pytest.fixture
def hook():
    return AutoRouterHook()


def _key(tier: str | None) -> MagicMock:
    mock = MagicMock()
    mock.metadata = {"tier": tier} if tier else {}
    mock.user_role = None
    return mock


def _admin_key() -> MagicMock:
    mock = MagicMock()
    mock.metadata = {}
    mock.user_role = "proxy_admin"
    return mock


async def test_pre_call_hook_explicit_think_command(hook):
    data = {
        "model": "kus-auto",
        "messages": [{"role": "user", "content": "/think почему небо синее"}],
    }
    with patch.object(hook, "_classify", AsyncMock(return_value=("chat", 0.99))) as spy:
        result = await hook.async_pre_call_hook(_key("chat_50"), None, data, "completion")
    # /think short-circuits — classifier must not be called
    spy.assert_not_awaited()
    assert result["model"] == "kus-reasoning"
    assert result["metadata"]["auto_routing"]["explicit_command"] is True
    assert result["metadata"]["auto_routing"]["classified"] == "reasoning"
    assert result["metadata"]["auto_routing"]["downgraded"] is False


async def test_pre_call_hook_explicit_code_command_free_downgrades(hook):
    data = {
        "model": "kus-auto",
        "messages": [{"role": "user", "content": "/code reverse a linked list"}],
    }
    result = await hook.async_pre_call_hook(_key("free"), None, data, "completion")
    # Free tier: classified=code, code→reasoning (not allowed)→chat
    assert result["model"] == "kus-chat"
    assert result["metadata"]["auto_routing"]["downgraded"] is True
    assert result["metadata"]["auto_routing"]["classified"] == "code"
    assert result["metadata"]["auto_routing"]["final_category"] == "chat"


async def test_pre_call_hook_router_failure_falls_back_to_tier_default(hook):
    data = {
        "model": "kus-auto",
        "messages": [{"role": "user", "content": "some ambiguous query"}],
    }
    with patch.object(hook, "_classify", AsyncMock(return_value=(None, 0.0))):
        result = await hook.async_pre_call_hook(_key("chat_50"), None, data, "completion")
    # Router failed → chat_50 default = chat
    assert result["model"] == "kus-chat"


async def test_pre_call_hook_low_confidence_falls_back_to_tier_default(hook):
    data = {
        "model": "kus-auto",
        "messages": [{"role": "user", "content": "ambiguous query"}],
    }
    with patch.object(hook, "_classify", AsyncMock(return_value=("code", 0.3))):
        result = await hook.async_pre_call_hook(_key("chat_50"), None, data, "completion")
    assert result["model"] == "kus-chat"


async def test_pre_call_hook_high_confidence_code_for_chat_50(hook):
    data = {
        "model": "kus-auto",
        "messages": [{"role": "user", "content": "write a python function"}],
    }
    with patch.object(hook, "_classify", AsyncMock(return_value=("code", 0.9))):
        result = await hook.async_pre_call_hook(_key("chat_50"), None, data, "completion")
    assert result["model"] == "kus-coder"
    assert result["metadata"]["auto_routing"]["downgraded"] is False
    assert result["metadata"]["auto_routing"]["confidence"] == 0.9


async def test_pre_call_hook_api_100_explicit_override_respected(hook):
    data = {
        "model": "kus-coder",
        "messages": [{"role": "user", "content": "hi"}],
        "metadata": {"x-auto-route": "false"},
    }
    with patch.object(hook, "_classify", AsyncMock(return_value=("chat", 0.9))) as spy:
        result = await hook.async_pre_call_hook(_key("api_100"), None, data, "completion")
    spy.assert_not_awaited()
    assert result["model"] == "kus-coder"


async def test_pre_call_hook_non_completion_passes_through(hook):
    data = {"model": "kus-embed", "input": "test"}
    with patch.object(hook, "_classify", AsyncMock(return_value=("code", 0.9))) as spy:
        result = await hook.async_pre_call_hook(_key("chat_50"), None, data, "embeddings")
    spy.assert_not_awaited()
    assert result["model"] == "kus-embed"


async def test_pre_call_hook_acompletion_call_type_is_handled(hook):
    # LiteLLM's async path sends call_type="acompletion" — must be routed too.
    data = {
        "model": "kus-auto",
        "messages": [{"role": "user", "content": "write a python function"}],
    }
    with patch.object(hook, "_classify", AsyncMock(return_value=("code", 0.9))):
        result = await hook.async_pre_call_hook(_key("chat_50"), None, data, "acompletion")
    assert result["model"] == "kus-coder"


async def test_pre_call_hook_admin_role_bypasses_tier_enforcement(hook):
    # Master-key / admin calls with a NON-alias incoming model (e.g.
    # "kus-auto" sentinel) still get classified, but their tier is api_100
    # so every classified category maps through without downgrade.
    data = {
        "model": "kus-auto",
        "messages": [{"role": "user", "content": "write a python function"}],
    }
    with patch.object(hook, "_classify", AsyncMock(return_value=("code", 0.9))):
        result = await hook.async_pre_call_hook(_admin_key(), None, data, "completion")
    assert result["model"] == "kus-coder"
    assert result["metadata"]["auto_routing"]["tier"] == "api_100"
    assert result["metadata"]["auto_routing"]["downgraded"] is False


async def test_pre_call_hook_admin_explicit_kus_alias_is_respected(hook):
    # Admin / master-key calls that already name a concrete kus-* alias
    # (e.g. the Phase 6A eval harness pinning role=reasoning → kus-reasoning)
    # must NOT be re-classified by bge-m3 — otherwise eval scores swing
    # based on classifier verdict rather than model-quality.
    data = {
        "model": "kus-reasoning",
        "messages": [{"role": "user", "content": "What is quicksort?"}],
    }
    with patch.object(hook, "_classify", AsyncMock(return_value=("chat", 0.95))) as spy:
        result = await hook.async_pre_call_hook(_admin_key(), None, data, "completion")
    spy.assert_not_awaited()
    assert result["model"] == "kus-reasoning"  # unchanged


async def test_pre_call_hook_admin_explicit_kus_coder_is_respected(hook):
    data = {
        "model": "kus-coder",
        "messages": [{"role": "user", "content": "hello"}],  # chat-like, but admin pinned coder
    }
    with patch.object(hook, "_classify", AsyncMock(return_value=("chat", 0.95))) as spy:
        result = await hook.async_pre_call_hook(_admin_key(), None, data, "completion")
    spy.assert_not_awaited()
    assert result["model"] == "kus-coder"  # unchanged


async def test_pre_call_hook_empty_messages_passes_through(hook):
    data = {"model": "kus-chat", "messages": []}
    result = await hook.async_pre_call_hook(_key("chat_50"), None, data, "completion")
    assert result["model"] == "kus-chat"


async def test_pre_call_hook_no_tier_defaults_to_free(hook):
    data = {
        "model": "kus-auto",
        "messages": [{"role": "user", "content": "/code write function"}],
    }
    result = await hook.async_pre_call_hook(_key(None), None, data, "completion")
    # No tier → free → code downgrades → chat
    assert result["model"] == "kus-chat"


async def test_pre_call_hook_thinking_auto_enabled_when_classified_reasoning(hook):
    data = {
        "model": "kus-auto",
        "messages": [{"role": "user", "content": "explain quantum mechanics in depth"}],
    }
    with patch.object(hook, "_classify", AsyncMock(return_value=("reasoning", 0.85))):
        result = await hook.async_pre_call_hook(_key("chat_50"), None, data, "completion")
    assert result["model"] == "kus-reasoning"
    assert result["extra_body"]["chat_template_kwargs"]["enable_thinking"] is True


async def test_pre_call_hook_multimodal_message_picks_first_text_part(hook):
    data = {
        "model": "kus-auto",
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": "http://x/img.png"}},
                    {"type": "text", "text": "/code сгенерируй SQL"},
                ],
            }
        ],
    }
    result = await hook.async_pre_call_hook(_key("chat_50"), None, data, "completion")
    assert result["model"] == "kus-coder"
    assert result["metadata"]["auto_routing"]["explicit_command"] is True


async def test_pre_call_hook_metadata_preserves_existing_keys(hook):
    data = {
        "model": "kus-auto",
        "messages": [{"role": "user", "content": "/think hello"}],
        "metadata": {"user_id": "u42", "trace_id": "abc"},
    }
    result = await hook.async_pre_call_hook(_key("chat_50"), None, data, "completion")
    # auto_routing added; pre-existing metadata untouched
    assert result["metadata"]["user_id"] == "u42"
    assert result["metadata"]["trace_id"] == "abc"
    assert result["metadata"]["auto_routing"]["final_alias"] == "kus-reasoning"


# === Phase 9C — companion counter coverage ====================================


def _counter_value(counter, **labels) -> float:
    """Read the internal counter value for a specific label-set."""
    sample = counter.labels(**labels)
    return sample._value.get()  # type: ignore[attr-defined]


async def test_tier_downgrades_counter_increments_on_downgrade(hook):
    from kycai.routing.auto_router_hook import tier_downgrades_total

    before = _counter_value(
        tier_downgrades_total,
        tier="free",
        from_category="code",
        to_category="chat",
    )
    data = {
        "model": "kus-auto",
        "messages": [{"role": "user", "content": "/code reverse a linked list"}],
    }
    await hook.async_pre_call_hook(_key("free"), None, data, "completion")
    after = _counter_value(
        tier_downgrades_total,
        tier="free",
        from_category="code",
        to_category="chat",
    )
    assert after == before + 1


async def test_tier_downgrades_counter_silent_when_no_downgrade(hook):
    from kycai.routing.auto_router_hook import tier_downgrades_total

    before = _counter_value(
        tier_downgrades_total,
        tier="chat_50",
        from_category="code",
        to_category="chat",
    )
    data = {
        "model": "kus-auto",
        "messages": [{"role": "user", "content": "write a python function"}],
    }
    with patch.object(hook, "_classify", AsyncMock(return_value=("code", 0.9))):
        await hook.async_pre_call_hook(_key("chat_50"), None, data, "completion")
    after = _counter_value(
        tier_downgrades_total,
        tier="chat_50",
        from_category="code",
        to_category="chat",
    )
    # chat_50 allows code — no downgrade → counter must not move.
    assert after == before


async def test_explicit_overrides_counter_increments_on_code_command(hook):
    from kycai.routing.auto_router_hook import explicit_overrides_total

    before = _counter_value(explicit_overrides_total, command="code", tier="chat_50")
    data = {
        "model": "kus-auto",
        "messages": [{"role": "user", "content": "/code write sql"}],
    }
    await hook.async_pre_call_hook(_key("chat_50"), None, data, "completion")
    after = _counter_value(explicit_overrides_total, command="code", tier="chat_50")
    assert after == before + 1


async def test_explicit_overrides_counter_increments_on_think_command(hook):
    from kycai.routing.auto_router_hook import explicit_overrides_total

    before = _counter_value(
        explicit_overrides_total, command="reasoning", tier="chat_50"
    )
    data = {
        "model": "kus-auto",
        "messages": [{"role": "user", "content": "/think explain"}],
    }
    await hook.async_pre_call_hook(_key("chat_50"), None, data, "completion")
    after = _counter_value(
        explicit_overrides_total, command="reasoning", tier="chat_50"
    )
    assert after == before + 1


async def test_explicit_overrides_silent_on_classifier_routing(hook):
    from kycai.routing.auto_router_hook import explicit_overrides_total

    before = _counter_value(explicit_overrides_total, command="code", tier="chat_50")
    data = {
        "model": "kus-auto",
        "messages": [{"role": "user", "content": "write a python function"}],
    }
    with patch.object(hook, "_classify", AsyncMock(return_value=("code", 0.9))):
        await hook.async_pre_call_hook(_key("chat_50"), None, data, "completion")
    after = _counter_value(explicit_overrides_total, command="code", tier="chat_50")
    # No slash-command used → no explicit-override increment even though the
    # classifier ended up in the same category.
    assert after == before


async def test_category_distribution_tracks_final_category(hook):
    from kycai.routing.auto_router_hook import category_distribution_total

    before = _counter_value(category_distribution_total, category="reasoning")
    data = {
        "model": "kus-auto",
        "messages": [{"role": "user", "content": "/think hello"}],
    }
    await hook.async_pre_call_hook(_key("chat_50"), None, data, "completion")
    after = _counter_value(category_distribution_total, category="reasoning")
    assert after == before + 1


async def test_category_distribution_records_downgraded_final(hook):
    """When a code request is downgraded to chat on free, the *final* label
    is what's counted — not the classified one."""
    from kycai.routing.auto_router_hook import category_distribution_total

    before_chat = _counter_value(category_distribution_total, category="chat")
    before_code = _counter_value(category_distribution_total, category="code")
    data = {
        "model": "kus-auto",
        "messages": [{"role": "user", "content": "/code reverse list"}],
    }
    await hook.async_pre_call_hook(_key("free"), None, data, "completion")
    after_chat = _counter_value(category_distribution_total, category="chat")
    after_code = _counter_value(category_distribution_total, category="code")
    assert after_chat == before_chat + 1
    assert after_code == before_code  # classified=code but final=chat


# === Phase E.17 — cloud-promotion gate (canary removed) ===========
#
# Regression tests for the Stage 5 ``is_admin_canary`` removal. Before
# E.17, cloud promotion was gated by a tid allowlist (ROUTER_ADMIN_TIDS
# falling back to ADMIN_TELEGRAM_IDS), so any paid-tier user not on
# that list silently got the local alias regardless of plan. After
# E.17 the canonical gate is per-tier ``cloud_enabled`` plus a soft
# requirement that the call carry a telegram_id (per-user budget keyed
# on tid). These tests pin that contract.


def _key_with_tid(tier: str | None, tid: int | None) -> MagicMock:
    """Like ``_key`` but also populates ``metadata.telegram_id``.

    The cloud-promotion path reads ``telegram_id`` to key per-user
    budget tracking; without it, the call is treated as a master-key
    / proxy_admin probe and skipped.
    """
    mock = MagicMock()
    md: dict[str, object] = {}
    if tier:
        md["tier"] = tier
    if tid is not None:
        md["telegram_id"] = tid
    mock.metadata = md
    mock.user_role = None
    return mock


@pytest.fixture
def cloud_hook(monkeypatch):
    """Hook configured with cloud routing enabled and an EMPTY admin
    canary list — so any cloud-promotion that fires is by virtue of
    the per-tier gate, never the legacy tid allowlist.
    """
    monkeypatch.setenv("CLOUD_ROUTING_ENABLED", "true")
    monkeypatch.setenv("ROUTER_ADMIN_TIDS", "")
    monkeypatch.setenv("ADMIN_TELEGRAM_IDS", "")
    return AutoRouterHook()


def _budget_ok(remaining: float = 1.0):
    return MagicMock(allowed=True, remaining_usd=remaining, reason="ok")


def _budget_blocked():
    return MagicMock(allowed=False, remaining_usd=0.01, reason="daily_cap_would_exceed")


async def test_cloud_promotion_fires_for_api_100_non_admin_tid(
    cloud_hook, monkeypatch
):
    """E.17 regression: an enterprise (api_100) user whose telegram_id
    is NOT in the admin canary list still reaches the cloud scorer."""
    fake_profile = MagicMock()
    fake_profile.alias = "or-test-cloud"
    monkeypatch.setattr(
        "kycai.routing.auto_router_hook._PICK_CLOUD_AWARE_MODEL",
        lambda **_kw: fake_profile,
    )
    monkeypatch.setattr(
        "kycai.routing.auto_router_hook._CHECK_BUDGET",
        AsyncMock(return_value=_budget_ok(1.0)),
    )

    data = {
        "model": "kus-auto",
        "messages": [{"role": "user", "content": "explain quicksort"}],
    }
    with patch.object(
        cloud_hook, "_classify", AsyncMock(return_value=("reasoning", 0.9))
    ):
        result = await cloud_hook.async_pre_call_hook(
            _key_with_tid("api_100", 7497103506),
            None,
            data,
            "completion",
        )
    assert result["model"] == "or-test-cloud"
    assert result["metadata"]["auto_routing"]["cloud_chosen"] == "or-test-cloud"


async def test_cloud_promotion_fires_for_chat_50_non_admin_tid(
    cloud_hook, monkeypatch
):
    """chat_50 (pro plan) tier reaches cloud scorer too — pro plan
    has cloud_enabled=true (T0 cheap tier in cloud_tiers)."""
    fake_profile = MagicMock()
    fake_profile.alias = "or-test-cheap"
    monkeypatch.setattr(
        "kycai.routing.auto_router_hook._PICK_CLOUD_AWARE_MODEL",
        lambda **_kw: fake_profile,
    )
    monkeypatch.setattr(
        "kycai.routing.auto_router_hook._CHECK_BUDGET",
        AsyncMock(return_value=_budget_ok(0.20)),
    )

    data = {
        "model": "kus-auto",
        "messages": [{"role": "user", "content": "explain calculus"}],
    }
    with patch.object(
        cloud_hook, "_classify", AsyncMock(return_value=("reasoning", 0.9))
    ):
        result = await cloud_hook.async_pre_call_hook(
            _key_with_tid("chat_50", 11111111),
            None,
            data,
            "completion",
        )
    assert result["model"] == "or-test-cheap"
    assert result["metadata"]["auto_routing"]["cloud_chosen"] == "or-test-cheap"


async def test_cloud_promotion_fires_for_chat_30_non_admin_tid(
    cloud_hook, monkeypatch
):
    """chat_30 maps to ``pro`` plan in TIER_CLOUD_MATRIX, also cloud_enabled."""
    fake_profile = MagicMock()
    fake_profile.alias = "or-test-cheap"
    monkeypatch.setattr(
        "kycai.routing.auto_router_hook._PICK_CLOUD_AWARE_MODEL",
        lambda **_kw: fake_profile,
    )
    monkeypatch.setattr(
        "kycai.routing.auto_router_hook._CHECK_BUDGET",
        AsyncMock(return_value=_budget_ok(0.20)),
    )

    data = {
        "model": "kus-auto",
        "messages": [{"role": "user", "content": "explain calculus"}],
    }
    with patch.object(
        cloud_hook, "_classify", AsyncMock(return_value=("reasoning", 0.9))
    ):
        result = await cloud_hook.async_pre_call_hook(
            _key_with_tid("chat_30", 22222222),
            None,
            data,
            "completion",
        )
    assert result["metadata"]["auto_routing"]["cloud_chosen"] == "or-test-cheap"


async def test_cloud_promotion_fires_for_admin_tier_non_canary_tid(
    cloud_hook, monkeypatch
):
    """The ``admin`` tier cloud row was historically reachable only via
    the canary tid list. Post-E.17 it's reachable for any caller whose
    metadata.tier is "admin" (set by admin_sync) regardless of canary."""
    fake_profile = MagicMock()
    fake_profile.alias = "or-test-premium"
    monkeypatch.setattr(
        "kycai.routing.auto_router_hook._PICK_CLOUD_AWARE_MODEL",
        lambda **_kw: fake_profile,
    )
    monkeypatch.setattr(
        "kycai.routing.auto_router_hook._CHECK_BUDGET",
        AsyncMock(return_value=_budget_ok(1.0)),
    )

    data = {
        "model": "kus-auto",
        "messages": [{"role": "user", "content": "design distributed system"}],
    }
    with patch.object(
        cloud_hook, "_classify", AsyncMock(return_value=("reasoning", 0.9))
    ):
        result = await cloud_hook.async_pre_call_hook(
            _key_with_tid("admin", 33333333),
            None,
            data,
            "completion",
        )
    assert result["metadata"]["auto_routing"]["cloud_chosen"] == "or-test-premium"


async def test_cloud_promotion_skipped_for_free_with_tid(
    cloud_hook, monkeypatch
):
    """Free plan must NOT reach cloud-promotion path even with a valid tid.
    The scorer must never be invoked for a free-tier caller."""
    sentinel = MagicMock(side_effect=AssertionError("scorer must not be called"))
    monkeypatch.setattr(
        "kycai.routing.auto_router_hook._PICK_CLOUD_AWARE_MODEL",
        sentinel,
    )

    data = {
        "model": "kus-auto",
        "messages": [{"role": "user", "content": "/think reasoning question"}],
    }
    result = await cloud_hook.async_pre_call_hook(
        _key_with_tid("free", 7497103506),
        None,
        data,
        "completion",
    )
    sentinel.assert_not_called()
    assert result["metadata"]["auto_routing"]["cloud_chosen"] is None


async def test_cloud_promotion_skipped_when_no_tid(cloud_hook, monkeypatch):
    """Master-key / proxy_admin role calls without telegram_id metadata
    must skip cloud promotion (per-user budget tracking impossible without a tid)."""
    sentinel = MagicMock(side_effect=AssertionError("scorer must not be called"))
    monkeypatch.setattr(
        "kycai.routing.auto_router_hook._PICK_CLOUD_AWARE_MODEL",
        sentinel,
    )

    data = {
        "model": "kus-auto",
        "messages": [{"role": "user", "content": "/think hi"}],
    }
    # api_100 tier, but no telegram_id → cloud skipped by tid soft-gate.
    result = await cloud_hook.async_pre_call_hook(
        _key_with_tid("api_100", None),
        None,
        data,
        "completion",
    )
    sentinel.assert_not_called()
    assert result["metadata"]["auto_routing"]["cloud_chosen"] is None


async def test_cloud_promotion_blocked_by_budget_gate(cloud_hook, monkeypatch):
    """Even for paid tier with tid, if budget gate denies, cloud_chosen
    must stay None and the scorer must not be invoked. This pins the
    contract that Phase E.8 race-window enforcement still applies."""
    sentinel = MagicMock(
        side_effect=AssertionError("scorer must not be called when budget denies")
    )
    monkeypatch.setattr(
        "kycai.routing.auto_router_hook._PICK_CLOUD_AWARE_MODEL",
        sentinel,
    )
    monkeypatch.setattr(
        "kycai.routing.auto_router_hook._CHECK_BUDGET",
        AsyncMock(return_value=_budget_blocked()),
    )

    data = {
        "model": "kus-auto",
        "messages": [{"role": "user", "content": "/think test"}],
    }
    with patch.object(
        cloud_hook, "_classify", AsyncMock(return_value=("reasoning", 0.9))
    ):
        result = await cloud_hook.async_pre_call_hook(
            _key_with_tid("api_100", 7497103506),
            None,
            data,
            "completion",
        )
    sentinel.assert_not_called()
    assert result["metadata"]["auto_routing"]["cloud_chosen"] is None
    assert result["model"].startswith("kus-")  # local fallback


# === Phase E.19 — paid-tier explicit kus-* alias bypass ====================
#
# Pre-E.19 only admin master-key calls had their explicit kus-* alias
# choice respected. Paid Telegram users sending model=kus-coder (e.g. via
# the /code agentic pipeline) had their request reclassified by bge-m3
# and could end up promoted to a cloud reasoning alias if the content
# looked reasoning-shaped. These tests pin the new contract: any tier
# whose ``allowed`` set covers the requested alias's category gets the
# explicit choice respected unconditionally.


async def test_explicit_kus_coder_respected_for_chat_50(hook):
    """chat_50 tier allows code → explicit model=kus-coder must NOT be
    reclassified, even when the message body looks reasoning-shaped."""
    data = {
        "model": "kus-coder",
        "messages": [
            {"role": "user", "content": "explain the architecture deeply"}
        ],
    }
    with patch.object(
        hook, "_classify", AsyncMock(return_value=("reasoning", 0.95))
    ) as spy:
        result = await hook.async_pre_call_hook(
            _key("chat_50"), None, data, "completion"
        )
    spy.assert_not_awaited()  # classifier must NOT run
    assert result["model"] == "kus-coder"


async def test_explicit_kus_reasoning_respected_for_api_100(hook):
    """api_100 (enterprise) tier allows reasoning → explicit
    model=kus-reasoning bypasses bge-m3 + cloud-promotion."""
    data = {
        "model": "kus-reasoning",
        "messages": [{"role": "user", "content": "hi"}],
    }
    with patch.object(
        hook, "_classify", AsyncMock(return_value=("chat", 0.99))
    ) as spy:
        result = await hook.async_pre_call_hook(
            _key("api_100"), None, data, "completion"
        )
    spy.assert_not_awaited()
    assert result["model"] == "kus-reasoning"


async def test_explicit_kus_coder_falls_through_for_free_tier(hook):
    """Free tier doesn't allow code → explicit model=kus-coder falls
    through to classifier, which downgrades to chat."""
    data = {
        "model": "kus-coder",
        "messages": [{"role": "user", "content": "/code reverse list"}],
    }
    result = await hook.async_pre_call_hook(_key("free"), None, data, "completion")
    # Free can't access code — downgrade chain runs.
    assert result["model"] == "kus-chat"
    assert result["metadata"]["auto_routing"]["downgraded"] is True


async def test_explicit_kus_chat_respected_for_chat_30(hook):
    """chat_30 tier allows chat → explicit kus-chat respected."""
    data = {
        "model": "kus-chat",
        "messages": [{"role": "user", "content": "write production python"}],
    }
    with patch.object(
        hook, "_classify", AsyncMock(return_value=("code", 0.95))
    ) as spy:
        result = await hook.async_pre_call_hook(
            _key("chat_30"), None, data, "completion"
        )
    spy.assert_not_awaited()
    assert result["model"] == "kus-chat"


async def test_non_kus_alias_still_classified(hook):
    """Non-kus-* model (e.g. ``kycai`` virtual model) does NOT bypass
    the classifier even at api_100 tier — only the local kus-* aliases
    are eligible for E.19 bypass."""
    data = {
        "model": "kycai",
        "messages": [{"role": "user", "content": "write a python function"}],
    }
    with patch.object(
        hook, "_classify", AsyncMock(return_value=("code", 0.95))
    ) as spy:
        result = await hook.async_pre_call_hook(
            _key("api_100"), None, data, "completion"
        )
    spy.assert_awaited_once()
    assert result["model"] == "kus-coder"  # routed by classifier


async def test_cloud_promotion_skipped_when_master_flag_off(monkeypatch):
    """CLOUD_ROUTING_ENABLED=false short-circuits the entire cloud
    promotion block — scorer must never be touched."""
    monkeypatch.setenv("CLOUD_ROUTING_ENABLED", "false")
    monkeypatch.setenv("ROUTER_ADMIN_TIDS", "")
    monkeypatch.setenv("ADMIN_TELEGRAM_IDS", "")
    hook_local = AutoRouterHook()

    sentinel = MagicMock(side_effect=AssertionError("scorer must not be called"))
    monkeypatch.setattr(
        "kycai.routing.auto_router_hook._PICK_CLOUD_AWARE_MODEL",
        sentinel,
    )

    data = {
        "model": "kus-auto",
        "messages": [{"role": "user", "content": "/think test"}],
    }
    result = await hook_local.async_pre_call_hook(
        _key_with_tid("api_100", 7497103506),
        None,
        data,
        "completion",
    )
    sentinel.assert_not_called()
    assert result["metadata"]["auto_routing"]["cloud_chosen"] is None
