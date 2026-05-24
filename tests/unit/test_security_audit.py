"""Unit tests for kycai.security.audit (Prom counters + timer)."""

from __future__ import annotations

import time

import pytest

from kycai.security import audit


def _needs_prom() -> None:
    if not audit._ENABLED:
        pytest.skip("prometheus_client not installed")


def test_record_tool_call_increments_ok_counter():
    _needs_prom()
    before = audit._tool_requests.labels(tool="search", outcome="ok")._value.get()
    audit.record_tool_call(tool="search", outcome="ok", latency_s=0.123)
    after = audit._tool_requests.labels(tool="search", outcome="ok")._value.get()
    assert after == before + 1


def test_record_tool_call_increments_quota_counter():
    _needs_prom()
    before = audit._tool_requests.labels(tool="fetch", outcome="quota")._value.get()
    audit.record_tool_call(
        tool="fetch",
        outcome="quota",
        latency_s=0.0,
        user_id="tg:42",
        reason="daily_limit_hit",
    )
    after = audit._tool_requests.labels(tool="fetch", outcome="quota")._value.get()
    assert after == before + 1


def test_record_tool_call_observes_latency():
    _needs_prom()
    # Histogram exposes _sum for cumulative observed seconds.
    before = audit._tool_latency.labels(tool="search")._sum.get()
    audit.record_tool_call(tool="search", outcome="ok", latency_s=0.5)
    after = audit._tool_latency.labels(tool="search")._sum.get()
    assert after - before == pytest.approx(0.5, rel=1e-6)


def test_record_guardrail_block_increments():
    _needs_prom()
    before = audit._guardrail_blocks.labels(category="harmful")._value.get()
    audit.record_guardrail_block("harmful", detail="pattern=csam", user_id="tg:1")
    after = audit._guardrail_blocks.labels(category="harmful")._value.get()
    assert after == before + 1


def test_tool_timer_measures_elapsed():
    with audit.tool_timer() as d:
        time.sleep(0.01)
    assert d["elapsed"] >= 0.01
    assert d["elapsed"] < 1.0  # sanity


def test_tool_timer_records_on_exception():
    try:
        with audit.tool_timer() as d:
            time.sleep(0.01)
            raise RuntimeError("boom")
    except RuntimeError:
        pass
    assert d["elapsed"] >= 0.01
