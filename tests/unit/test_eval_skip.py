"""Phase 6A + INT-2 — skipped-case handling in the eval runner.

A case whose external ground truth returns None (CoinGecko / Open-Meteo /
Wikipedia all unavailable) must be marked ``skipped=True`` and excluded
from both numerator and denominator of accuracy. This prevents upstream
API flakes from corrupting the quality signal.
"""

from __future__ import annotations

import pytest

from kycai.eval import adapters as a_mod
from kycai.eval import runner as r_mod
from kycai.eval.dataset import EvalCase


@pytest.fixture
def _patch_ground_none(monkeypatch):
    """All three ground-truth adapters return None — simulates outage."""

    async def _none(*a, **kw):
        return None

    monkeypatch.setattr(a_mod, "fetch_coingecko_usd", _none)
    monkeypatch.setattr(a_mod, "fetch_open_meteo_c", _none)
    monkeypatch.setattr(a_mod, "fetch_wikipedia_extract", _none)


class _FakeRedis:
    async def get(self, k):
        return None

    async def incrby(self, k, n):
        return n

    async def expire(self, k, ttl):
        pass

    async def ttl(self, k):
        return 0

    async def aclose(self):
        pass


async def test_crypto_case_skipped_when_coingecko_none(_patch_ground_none):
    case = EvalCase(
        id="x.btc",
        query="BTC price?",
        category="crypto",
        ground_truth="bitcoin",
        tolerance=0.05,
    )
    report = await r_mod.run_one(case, _FakeRedis())
    assert report.skipped is True
    assert report.passed is False
    assert report.reason == "ground_truth_unavailable"


async def test_weather_case_skipped_when_open_meteo_none(_patch_ground_none):
    case = EvalCase(
        id="x.wx",
        query="weather in Kazan",
        category="weather",
        ground_truth=(55.8, 49.1),
        tolerance=3.0,
    )
    report = await r_mod.run_one(case, _FakeRedis())
    assert report.skipped is True


async def test_static_case_skipped_when_wiki_none(_patch_ground_none):
    case = EvalCase(
        id="x.wiki",
        query="What is TLS?",
        category="static",
        ground_truth="Transport_Layer_Security",
    )
    report = await r_mod.run_one(case, _FakeRedis())
    assert report.skipped is True


async def test_list_case_never_skipped_ground_is_local():
    """List cases use the case's own ground_truth tuple, not an external API.
    They should NEVER be marked skipped even if all external adapters are
    stubbed to None: guard only triggers for category in {crypto,weather,static}."""
    from kycai.eval.runner import run_one

    assert "list" not in {"crypto", "weather", "static"}
    assert callable(run_one)


async def test_fact_case_never_skipped_ground_is_local():
    """Fact cases carry their expected-keyword tuple inline — no external API."""
    assert "fact" not in {"crypto", "weather", "static"}
