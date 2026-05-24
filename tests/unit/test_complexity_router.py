"""Unit tests for deployment/litellm/complexity_router.py.

The router is imported by path since it lives outside the `kycai` package
(it's mounted directly into the litellm-proxy container). This mirrors how
the container itself loads it.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_ROUTER_PATH = (
    Path(__file__).parent.parent.parent / "deployment" / "litellm" / "complexity_router.py"
)


@pytest.fixture(scope="module")
def router():
    spec = importlib.util.spec_from_file_location("complexity_router", _ROUTER_PATH)
    module = importlib.util.module_from_spec(spec)
    # Must be in sys.modules BEFORE exec_module — stdlib dataclasses resolves
    # type strings via sys.modules.get(cls.__module__), which returns None for
    # side-loaded modules otherwise (causes AttributeError on first @dataclass).
    sys.modules["complexity_router"] = module
    spec.loader.exec_module(module)
    return module


# ── baseline: the 5 reference cases committed with the router ──────────────────


@pytest.mark.parametrize(
    ("prompt", "expected_tier", "expected_model"),
    [
        ("Hi", "SIMPLE", "kus-chat"),
        ("Привет!", "SIMPLE", "kus-chat"),
        ("good morning", "SIMPLE", "kus-chat"),
        ("Пошагово объясни Kubernetes", "COMPLEX", "kus-reasoning"),
        ("Докажи теорему Пифагора", "COMPLEX", "kus-reasoning"),
        ("Спроектируй distributed Kafka для 1M QPS", "REASONING", "kus-reasoning"),
        (
            "Design an architecture for high-availability payment system",
            "REASONING",
            "kus-reasoning",
        ),
        ("Fix: def f(): return 1/0", "CODE", "kus-coder"),
        ("```python\ndef f(): return 1/0\n```", "CODE", "kus-coder"),
    ],
)
def test_reference_cases(router, prompt, expected_tier, expected_model):
    result = router.select_model(prompt)
    assert result["tier"] == expected_tier, f"{prompt!r}: {result}"
    assert result["target_model"] == expected_model


# ── design vs analyze overrides (single-marker precedence) ────────────────────


@pytest.mark.parametrize(
    "prompt",
    [
        "спроектируй микросервис",
        "Architect a new auth system",
        "design an event-driven pipeline",
        "разработай архитектуру для чата",
    ],
)
def test_design_markers_route_to_reasoning(router, prompt):
    result = router.select_model(prompt)
    assert result["tier"] == "REASONING"
    assert result["target_model"] == "kus-reasoning"


@pytest.mark.parametrize(
    "prompt",
    [
        "объясни как работает TCP",
        "проанализируй этот стектрейс",
        "prove that P != NP",
        "compare React and Vue",
        "walk me through async/await",
        "сравни Django и FastAPI",
    ],
)
def test_analyze_markers_route_to_reasoning_complex(router, prompt):
    result = router.select_model(prompt)
    assert result["tier"] == "COMPLEX"
    assert result["target_model"] == "kus-reasoning"


# ── code detection ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "prompt",
    [
        "def foo(): return 1",
        "class Bar(BaseModel):\n    pass",
        "SELECT * FROM users WHERE id = 1",
        "npm install react",
        "docker run --rm alpine echo hi",
        "Traceback (most recent call last):\n  File ...",
    ],
)
def test_code_patterns_route_to_coder(router, prompt):
    result = router.select_model(prompt)
    assert result["target_model"] == "kus-coder"
    assert result["tier"] == "CODE"


# ── simple greetings don't get upgraded ───────────────────────────────────────


@pytest.mark.parametrize(
    "prompt",
    ["hi", "hello", "привет", "пока", "thanks", "спасибо"],
)
def test_greetings_route_simple(router, prompt):
    result = router.select_model(prompt)
    assert result["tier"] == "SIMPLE"
    assert result["target_model"] == "kus-chat"


# ── empty / edge cases ────────────────────────────────────────────────────────


def test_empty_prompt(router):
    result = router.select_model("")
    assert result["tier"] == "SIMPLE"
    assert result["target_model"] == "kus-chat"


def test_whitespace_only_prompt(router):
    result = router.select_model("   \n\n  ")
    assert result["tier"] == "SIMPLE"


# ── shape of the response ─────────────────────────────────────────────────────


def test_response_shape(router):
    result = router.select_model("Объясни GIL")
    assert set(result.keys()) == {"target_model", "tier", "score", "signals"}
    for key in (
        "code",
        "reasoning",
        "technical",
        "tokens",
        "simple",
        "design_count",
        "analyze_count",
    ):
        assert key in result["signals"], key


def test_tier_to_model_mapping(router):
    assert router.TIER_TO_MODEL[router.Tier.SIMPLE] == "kus-chat"
    assert router.TIER_TO_MODEL[router.Tier.MEDIUM] == "kus-chat"
    assert router.TIER_TO_MODEL[router.Tier.COMPLEX] == "kus-reasoning"
    assert router.TIER_TO_MODEL[router.Tier.REASONING] == "kus-reasoning"
    assert router.TIER_TO_MODEL[router.Tier.CODE] == "kus-coder"


# ── score weights are within documented bounds ────────────────────────────────


def test_weights_sum_is_reasonable(router):
    """The documented weights sum to 0.90 positive + -0.05 negative.

    (code 0.30 + reasoning 0.35 + tech 0.20 + tokens 0.10) - simple 0.05.
    """
    # With all max signals + no "simple": 0.30+0.35+0.20+0.10 = 0.95
    sigs = router.Signals(
        code_presence=1.0,
        reasoning_markers=1.0,
        technical_terms=1.0,
        token_count=1.0,
        simple_indicators=0.0,
    )
    assert abs(sigs.score - 0.95) < 1e-9


def test_simple_indicators_penalize_score(router):
    """simple_indicators should subtract, not add."""
    with_simple = router.Signals(0, 0, 0, 0, 1.0)
    without_simple = router.Signals(0, 0, 0, 0, 0)
    assert with_simple.score < without_simple.score


# ── MUST-pass embedded reference ──────────────────────────────────────────────


def test_embedded_reference_suite(router):
    """Ensure the 5 cases shipped in the router's __main__ all pass.

    This mirrors what `docker exec kyc-litellm-proxy-1 python3
    /app/complexity_router.py` asserts at module-run time.
    """
    expected = {
        "Hi": "SIMPLE",
        "Пошагово объясни Kubernetes": "COMPLEX",
        "Докажи теорему Пифагора": "COMPLEX",
        "Спроектируй distributed Kafka для 1M QPS": "REASONING",
        "Fix: def f(): return 1/0": "CODE",
    }
    for prompt, expected_tier in expected.items():
        assert router.select_model(prompt)["tier"] == expected_tier, prompt
