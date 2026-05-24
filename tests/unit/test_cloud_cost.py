"""Unit tests for the post-call cloud cost writer (Stage 5.0 prerequisite).

Covers:
- Alias gating: local aliases short-circuit, unknown aliases short-circuit,
  cloud aliases proceed.
- Cost extraction: LiteLLM-enriched path, model_extra path, usage._cost
  path, fallback to ModelProfile per-mtok rates when all fail.
- User-id parsing: tg:<int> ok, non-tg None, garbage None.
- Prometheus metrics: cost counter inc, latency observation, skip counter
  on missing usage.
- Metrics-only fallback when no session_factory is registered (the
  default state for tests and before main.py startup completes).
- DB persistence path: mock session_factory, verify the atomic upsert
  and CloudCallLog insert happen with the right payload.
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from kycai.llm import cloud_cost as cc
from kycai.observability import metrics as mx


# ── fake LiteLLM response builders ─────────────────────────────────────────


def _resp(
    *,
    prompt_tokens: int = 500,
    completion_tokens: int = 300,
    response_cost: float | None = None,
    gen_id: str | None = None,
) -> Any:
    """A minimal quack-alike of an OpenAI/LiteLLM ChatCompletion response.

    We use plain ``type(...)`` objects rather than MagicMock because
    MagicMock auto-generates attributes that confuse ``_cost_from_response``
    (reading ``usage._cost`` on a MagicMock returns another MagicMock,
    which ``float()`` happily converts to 1.0 — a silent false positive).
    """
    usage = type("_Usage", (), {})()
    usage.prompt_tokens = prompt_tokens
    usage.completion_tokens = completion_tokens
    # _cost is an optional LiteLLM-enriched field; absent by default
    # so the absence path exercises _hidden_params / model_extra.
    # (Not setting it at all means hasattr() returns False.)

    r = type("_Resp", (), {})()
    r.usage = usage
    r.id = gen_id
    r._hidden_params = (
        {"response_cost": response_cost} if response_cost is not None else {}
    )
    r.model_extra = {}
    return r


def _resp_no_usage() -> Any:
    r = type("_Resp", (), {})()
    r.usage = None
    r.id = None
    r._hidden_params = {}
    r.model_extra = {}
    return r


# ── alias gating ───────────────────────────────────────────────────────────


class TestAliasGating:
    async def test_local_alias_short_circuits(self, monkeypatch):
        called = False

        def _inc_spy(**kw):
            nonlocal called
            called = True

        monkeypatch.setattr(mx, "inc_cloud_call_cost", _inc_spy)
        await cc.record_cloud_call(
            user_id="tg:42",
            model_alias="kus-chat",
            response=_resp(),
            latency_ms=100,
        )
        assert called is False  # no-op for local aliases

    async def test_unknown_alias_short_circuits(self, monkeypatch):
        called = False

        def _inc_spy(**kw):
            nonlocal called
            called = True

        monkeypatch.setattr(mx, "inc_cloud_call_cost", _inc_spy)
        await cc.record_cloud_call(
            user_id="tg:42",
            model_alias="not-a-real-model",
            response=_resp(),
            latency_ms=100,
        )
        assert called is False

    async def test_cloud_alias_records_metrics(self, monkeypatch):
        cost_seen: dict[str, Any] = {}
        latency_seen: dict[str, Any] = {}

        def _inc_spy(**kw):
            cost_seen.update(kw)

        def _obs_spy(**kw):
            latency_seen.update(kw)

        monkeypatch.setattr(mx, "inc_cloud_call_cost", _inc_spy)
        monkeypatch.setattr(mx, "observe_cloud_call_latency", _obs_spy)
        cc.set_session_factory(None)  # metrics-only path

        await cc.record_cloud_call(
            user_id="tg:42",
            model_alias="or-sonnet-4",
            response=_resp(prompt_tokens=1000, completion_tokens=500),
            latency_ms=3142,
        )

        assert cost_seen.get("model_alias") == "or-sonnet-4"
        assert cost_seen.get("cost_usd", 0) > 0
        assert latency_seen == {"model_alias": "or-sonnet-4", "latency_ms": 3142}


# ── cost extraction ────────────────────────────────────────────────────────


class TestCostExtraction:
    def test_response_cost_from_hidden_params(self):
        r = _resp(response_cost=0.0042)
        assert cc._cost_from_response(r) == pytest.approx(0.0042)

    def test_response_cost_missing_returns_none(self):
        r = _resp()
        # No response_cost in hidden_params or model_extra.
        assert cc._cost_from_response(r) is None

    def test_response_cost_from_model_extra(self):
        r = _resp()
        r.model_extra = {"response_cost": 0.0077}
        r._hidden_params = {}
        assert cc._cost_from_response(r) == pytest.approx(0.0077)

    async def test_fallback_uses_profile_rates(self, monkeypatch):
        """When response carries no cost, writer falls back to the
        per-million-token rates on the ModelProfile."""
        captured: dict[str, Any] = {}

        def _inc_spy(**kw):
            captured.update(kw)

        monkeypatch.setattr(mx, "inc_cloud_call_cost", _inc_spy)
        monkeypatch.setattr(mx, "observe_cloud_call_latency", lambda **kw: None)
        cc.set_session_factory(None)

        from kycai.routing.model_registry import get_profile

        p = get_profile("or-sonnet-4")
        # Registry rates per million tokens — with 1M in + 1M out the
        # expected total is in_rate + out_rate.
        expected = p.cost_per_mtok_in + p.cost_per_mtok_out

        await cc.record_cloud_call(
            user_id=None,
            model_alias="or-sonnet-4",
            response=_resp(prompt_tokens=1_000_000, completion_tokens=1_000_000),
            latency_ms=0,
        )

        assert captured["cost_usd"] == pytest.approx(expected)


# ── user-id parsing ────────────────────────────────────────────────────────


class TestUserIdParse:
    def test_tg_int_parsed(self):
        assert cc._extract_tg_id("tg:44823716") == 44823716

    def test_non_tg_returns_none(self):
        assert cc._extract_tg_id("api:caller") is None
        assert cc._extract_tg_id("eval-case-1") is None

    def test_garbage_tg_returns_none(self):
        assert cc._extract_tg_id("tg:notanumber") is None
        assert cc._extract_tg_id("") is None
        assert cc._extract_tg_id(None) is None


# ── missing usage path ─────────────────────────────────────────────────────


class TestMissingUsage:
    async def test_missing_usage_increments_skip(self, monkeypatch):
        reasons: list[str] = []

        def _skip_spy(**kw):
            reasons.append(kw.get("reason", ""))

        monkeypatch.setattr(mx, "inc_cloud_call_skipped", _skip_spy)
        monkeypatch.setattr(mx, "inc_cloud_call_cost", lambda **kw: None)
        cc.set_session_factory(None)

        await cc.record_cloud_call(
            user_id="tg:1",
            model_alias="or-deepseek",
            response=_resp_no_usage(),
            latency_ms=10,
        )
        assert reasons == ["missing_usage"]


# ── metrics-only mode vs DB mode ───────────────────────────────────────────


class TestMetricsOnlyMode:
    async def test_no_session_factory_skips_db(self, monkeypatch):
        """Default state — DB writes never attempted."""
        monkeypatch.setattr(mx, "inc_cloud_call_cost", lambda **kw: None)
        monkeypatch.setattr(mx, "observe_cloud_call_latency", lambda **kw: None)
        cc.set_session_factory(None)
        # Spy the internal _persist to ensure it is not called.
        persist_called = False

        async def _persist_spy(**kw):
            nonlocal persist_called
            persist_called = True

        monkeypatch.setattr(cc, "_persist", _persist_spy)

        await cc.record_cloud_call(
            user_id="tg:42",
            model_alias="or-free",
            response=_resp(),
            latency_ms=100,
        )
        assert persist_called is False


# ── DB persistence path ────────────────────────────────────────────────────


class _FakeSession:
    def __init__(self):
        self.executed: list[Any] = []
        self.added: list[Any] = []
        self.committed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self, stmt, params=None):
        self.executed.append((str(stmt), params))
        # Return a fake result for SELECT (scalar_one_or_none).
        fake = MagicMock()
        # Simulate finding the user uuid on the first SELECT.
        fake.scalar_one_or_none.return_value = uuid.uuid4()
        return fake

    def add(self, obj):
        self.added.append(obj)

    async def commit(self):
        self.committed = True


class _FakeSessionFactory:
    def __init__(self, session: _FakeSession):
        self._session = session

    def __call__(self):
        return self._session


class TestDbPersistencePath:
    async def test_persist_writes_upsert_and_log_when_user_found(self, monkeypatch):
        monkeypatch.setattr(mx, "inc_cloud_call_cost", lambda **kw: None)
        monkeypatch.setattr(mx, "observe_cloud_call_latency", lambda **kw: None)
        cc._uuid_cache_clear()

        fake_session = _FakeSession()
        factory = _FakeSessionFactory(fake_session)
        cc.set_session_factory(factory)

        await cc.record_cloud_call(
            user_id="tg:99",
            model_alias="or-deepseek",
            response=_resp(prompt_tokens=100, completion_tokens=50, response_cost=0.0001),
            latency_ms=500,
        )

        # Teardown so other tests don't see a factory.
        cc.set_session_factory(None)

        # Two executes: the SELECT for user_uuid + the INSERT...ON CONFLICT
        # budget upsert. Plus one session.add for CloudCallLog.
        assert len(fake_session.executed) == 2
        assert any("user_cloud_budget" in sql for sql, _ in fake_session.executed)
        assert len(fake_session.added) == 1
        from kycai.db.models import CloudCallLog

        (log_row,) = fake_session.added
        assert isinstance(log_row, CloudCallLog)
        assert log_row.model_alias == "or-deepseek"
        assert log_row.input_tokens == 100
        assert log_row.output_tokens == 50
        assert log_row.latency_ms == 500
        assert log_row.cost_usd == Decimal("0.00010000")
        assert fake_session.committed is True

    async def test_persist_without_tg_user_still_logs(self, monkeypatch):
        """Non-tg user_id (e.g. eval-*) → no budget row but call log still
        writes with user_id=None so we have a full audit trail."""
        monkeypatch.setattr(mx, "inc_cloud_call_cost", lambda **kw: None)
        monkeypatch.setattr(mx, "observe_cloud_call_latency", lambda **kw: None)
        cc._uuid_cache_clear()

        fake_session = _FakeSession()
        cc.set_session_factory(_FakeSessionFactory(fake_session))

        await cc.record_cloud_call(
            user_id="eval-btc-ru",
            model_alias="or-free",
            response=_resp(response_cost=0.0),
            latency_ms=50,
        )
        cc.set_session_factory(None)

        # No SELECT for user UUID, no budget upsert.
        # Only the log row should be added.
        assert fake_session.executed == []
        assert len(fake_session.added) == 1

    async def test_db_exception_does_not_propagate(self, monkeypatch, caplog):
        """Inference must continue even when DB write fails."""
        monkeypatch.setattr(mx, "inc_cloud_call_cost", lambda **kw: None)
        monkeypatch.setattr(mx, "observe_cloud_call_latency", lambda **kw: None)

        class _BrokenSession:
            async def __aenter__(self):
                raise RuntimeError("db is down")

            async def __aexit__(self, *exc):
                return False

        cc.set_session_factory(lambda: _BrokenSession())
        # Should not raise.
        await cc.record_cloud_call(
            user_id="tg:1",
            model_alias="or-sonnet-4",
            response=_resp(),
            latency_ms=10,
        )
        cc.set_session_factory(None)
