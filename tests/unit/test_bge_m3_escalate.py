"""Phase 2 hybrid routing — bge-m3-escalate backend.

Covers the new ``_classify_with_backend(backend="bge-m3-escalate")``
branch added to ``AutoRouterHook``: bge-m3 first, escalate to
Arch-Router only when bge-m3's confidence is below
``ROUTER_ESCALATE_THRESHOLD``. The existing ``hybrid`` semantics
(Arch-Router first) are intentionally left dormant; tests for that
path live in ``test_auto_router_hook.py`` and remain unchanged.

Also covers the unified admin-source change in
``AutoRouterHook.__init__``: ``ROUTER_ADMIN_TIDS`` overrides if set,
otherwise ``ADMIN_TELEGRAM_IDS`` (the canonical bot-side env var) is
used. Eliminates the two-list drift caught during Phase 2.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from kycai.routing.auto_router_hook import AutoRouterHook


# ── Admin source unification ───────────────────────────────────────────


def test_router_admin_tids_takes_precedence(monkeypatch):
    """If ROUTER_ADMIN_TIDS is set, it wins over ADMIN_TELEGRAM_IDS."""
    monkeypatch.setenv("ROUTER_ADMIN_TIDS", "11111")
    monkeypatch.setenv("ADMIN_TELEGRAM_IDS", "22222,33333")
    hook = AutoRouterHook()
    assert hook._admin_tids == frozenset({11111})


def test_admin_telegram_ids_used_when_router_admin_tids_empty(monkeypatch):
    """ROUTER_ADMIN_TIDS empty → fall back to ADMIN_TELEGRAM_IDS."""
    monkeypatch.delenv("ROUTER_ADMIN_TIDS", raising=False)
    monkeypatch.setenv("ADMIN_TELEGRAM_IDS", "44823716,931625009")
    hook = AutoRouterHook()
    assert hook._admin_tids == frozenset({44823716, 931625009})


def test_admin_telegram_ids_handles_json_array_format(monkeypatch):
    """Pydantic-style JSON list strings (e.g. '[44823716, 931625009]')
    are parsed identically to the bot's settings parser."""
    monkeypatch.delenv("ROUTER_ADMIN_TIDS", raising=False)
    monkeypatch.setenv("ADMIN_TELEGRAM_IDS", "[44823716, 931625009]")
    hook = AutoRouterHook()
    assert hook._admin_tids == frozenset({44823716, 931625009})


def test_no_admin_source_yields_empty_set(monkeypatch):
    monkeypatch.delenv("ROUTER_ADMIN_TIDS", raising=False)
    monkeypatch.delenv("ADMIN_TELEGRAM_IDS", raising=False)
    hook = AutoRouterHook()
    assert hook._admin_tids == frozenset()


# ── Backend selection (admin canary) ──────────────────────────────────


def test_pick_backend_admin_routes_to_admin_backend(monkeypatch):
    monkeypatch.setenv("ADMIN_TELEGRAM_IDS", "44823716,931625009")
    monkeypatch.delenv("ROUTER_ADMIN_TIDS", raising=False)
    monkeypatch.setenv("ROUTER_ADMIN_BACKEND", "bge-m3-escalate")
    monkeypatch.setenv("ROUTER_BACKEND", "bge-m3")
    hook = AutoRouterHook()

    class _Key:
        metadata = {"telegram_id": 44823716}

    assert hook._pick_backend(_Key()) == "bge-m3-escalate"

    class _Key2:
        metadata = {"telegram_id": 931625009}

    assert hook._pick_backend(_Key2()) == "bge-m3-escalate"


def test_pick_backend_non_admin_uses_default(monkeypatch):
    monkeypatch.setenv("ADMIN_TELEGRAM_IDS", "44823716")
    monkeypatch.delenv("ROUTER_ADMIN_TIDS", raising=False)
    monkeypatch.setenv("ROUTER_ADMIN_BACKEND", "bge-m3-escalate")
    monkeypatch.setenv("ROUTER_BACKEND", "bge-m3")
    hook = AutoRouterHook()

    class _Key:
        metadata = {"telegram_id": 999999}

    assert hook._pick_backend(_Key()) == "bge-m3"


# ── Escalation threshold ──────────────────────────────────────────────


def test_escalate_threshold_default_is_industry_standard(monkeypatch):
    """When ROUTER_ESCALATE_THRESHOLD is unset, the default is 0.8 —
    the industry-standard 2026 threshold (BAAI bge-m3 docs, Nova OS
    production cascade). Bumped from 0.7 → 0.8 in commit 6b9b18a after
    a week of production distribution data showed 0.7 escalated more
    than necessary. The fallback to ``ROUTER_CONFIDENCE_THRESHOLD`` was
    a Phase B.2 ramp-up convenience that the 0.8 default supersedes."""
    monkeypatch.setenv("ROUTER_CONFIDENCE_THRESHOLD", "0.55")
    monkeypatch.delenv("ROUTER_ESCALATE_THRESHOLD", raising=False)
    hook = AutoRouterHook()
    assert hook._escalate_threshold == 0.8


def test_escalate_threshold_overrides_when_set(monkeypatch):
    monkeypatch.setenv("ROUTER_CONFIDENCE_THRESHOLD", "0.50")
    monkeypatch.setenv("ROUTER_ESCALATE_THRESHOLD", "0.70")
    hook = AutoRouterHook()
    assert hook._escalate_threshold == 0.70


# ── _classify_with_backend("bge-m3-escalate") behaviour ───────────────


@pytest.mark.asyncio
async def test_escalate_high_confidence_does_not_call_arch(monkeypatch):
    """bge-m3 conf >= threshold → no Arch-Router call."""
    monkeypatch.setenv("ROUTER_ESCALATE_THRESHOLD", "0.70")
    hook = AutoRouterHook()

    with patch.object(hook, "_classify", AsyncMock(return_value=("code", 0.85))):
        with patch.object(
            hook, "_arch_router_classify", AsyncMock(return_value=("reasoning", 1.0))
        ) as arch_mock:
            cat, conf, label = await hook._classify_with_backend(
                "test query", "bge-m3-escalate"
            )

    assert cat == "code"
    assert conf == 0.85
    assert label == "bge-m3-escalate-direct"
    arch_mock.assert_not_called()


@pytest.mark.asyncio
async def test_escalate_low_confidence_with_arch_agreement(monkeypatch):
    """bge-m3 conf < threshold + Arch-Router agrees → both win,
    confidence promoted to Arch's 1.0."""
    monkeypatch.setenv("ROUTER_ESCALATE_THRESHOLD", "0.70")
    hook = AutoRouterHook()

    with patch.object(hook, "_classify", AsyncMock(return_value=("reasoning", 0.55))):
        with patch.object(
            hook, "_arch_router_classify", AsyncMock(return_value=("reasoning", 1.0))
        ):
            cat, conf, label = await hook._classify_with_backend(
                "ambiguous", "bge-m3-escalate"
            )

    assert cat == "reasoning"
    assert conf == 1.0
    assert label == "arch-router-escalation-agree"


@pytest.mark.asyncio
async def test_escalate_low_confidence_with_arch_disagreement(monkeypatch):
    """bge-m3 says X with low conf, Arch-Router says Y → Y wins."""
    monkeypatch.setenv("ROUTER_ESCALATE_THRESHOLD", "0.70")
    hook = AutoRouterHook()

    with patch.object(hook, "_classify", AsyncMock(return_value=("chat", 0.55))):
        with patch.object(
            hook, "_arch_router_classify", AsyncMock(return_value=("reasoning", 1.0))
        ):
            cat, conf, label = await hook._classify_with_backend(
                "borderline", "bge-m3-escalate"
            )

    assert cat == "reasoning"
    assert conf == 1.0
    assert label == "arch-router-escalation-override"


@pytest.mark.asyncio
async def test_escalate_arch_failure_keeps_bge_m3_answer(monkeypatch):
    """bge-m3 low conf + Arch-Router miss → keep bge-m3 answer
    (best-effort), label reflects that arch wasn't used."""
    monkeypatch.setenv("ROUTER_ESCALATE_THRESHOLD", "0.70")
    hook = AutoRouterHook()

    with patch.object(hook, "_classify", AsyncMock(return_value=("code", 0.40))):
        with patch.object(
            hook, "_arch_router_classify", AsyncMock(return_value=(None, 0.0))
        ):
            cat, conf, label = await hook._classify_with_backend(
                "weird input", "bge-m3-escalate"
            )

    assert cat == "code"
    assert conf == 0.40
    assert label == "bge-m3-low-conf-no-arch"


@pytest.mark.asyncio
async def test_escalate_bge_failure_then_arch_success(monkeypatch):
    """bge-m3 returns (None, 0.0) → escalate; Arch-Router rescues."""
    monkeypatch.setenv("ROUTER_ESCALATE_THRESHOLD", "0.70")
    hook = AutoRouterHook()

    with patch.object(hook, "_classify", AsyncMock(return_value=(None, 0.0))):
        with patch.object(
            hook, "_arch_router_classify", AsyncMock(return_value=("code", 1.0))
        ):
            cat, conf, label = await hook._classify_with_backend(
                "bge-down", "bge-m3-escalate"
            )

    assert cat == "code"
    assert conf == 1.0
    # bge_category was None so the agree/override branch can't compare;
    # falls through to override (arch's answer is the one we use).
    assert label == "arch-router-escalation-override"


@pytest.mark.asyncio
async def test_escalate_both_classifiers_fail(monkeypatch):
    """bge-m3 and Arch-Router both miss → caller gets (None, 0.0) and
    uses tier default downstream."""
    monkeypatch.setenv("ROUTER_ESCALATE_THRESHOLD", "0.70")
    hook = AutoRouterHook()

    with patch.object(hook, "_classify", AsyncMock(return_value=(None, 0.0))):
        with patch.object(
            hook, "_arch_router_classify", AsyncMock(return_value=(None, 0.0))
        ):
            cat, conf, label = await hook._classify_with_backend(
                "everything-down", "bge-m3-escalate"
            )

    assert cat is None
    assert conf == 0.0
    assert label == "bge-m3-low-conf-no-arch"


# ── Existing backends still behave the same ──────────────────────────


@pytest.mark.asyncio
async def test_existing_hybrid_branch_unchanged(monkeypatch):
    """The legacy `hybrid` (arch-first) is dormant but must keep
    working — confirmation that the new branch didn't shadow it."""
    monkeypatch.setenv("ROUTER_ESCALATE_THRESHOLD", "0.70")
    hook = AutoRouterHook()

    with patch.object(
        hook, "_arch_router_classify", AsyncMock(return_value=("code", 1.0))
    ):
        with patch.object(hook, "_classify", AsyncMock()) as bge_mock:
            cat, conf, label = await hook._classify_with_backend(
                "query", "hybrid"
            )

    assert cat == "code"
    assert label == "arch-router"
    bge_mock.assert_not_called()


@pytest.mark.asyncio
async def test_default_bge_m3_branch_unchanged():
    hook = AutoRouterHook()
    with patch.object(hook, "_classify", AsyncMock(return_value=("chat", 0.95))):
        cat, conf, label = await hook._classify_with_backend("hi", "bge-m3")
    assert cat == "chat"
    assert conf == 0.95
    assert label == "bge-m3"
