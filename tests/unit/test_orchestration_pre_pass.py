"""Phase E.20 — orchestration heuristic + planner pre-pass.

The agent loop runs a deterministic planner subagent before the main
LLM turn when the user message is shaped like a multi-step DESIGN /
ANALYZE / RESEARCH ask. Pin the heuristic so future edits can't
silently regress activation rates.
"""

from __future__ import annotations

from kycai.agents.agent_loop import _looks_like_orchestration


# ── positive matches (Russian) ──────────────────────────────────────────────


def test_design_russian_long_matches() -> None:
    text = (
        "Спроектируй distributed event-sourcing architecture для "
        "финтех-стартапа с CQRS и Saga pattern, рассмотри trade-offs "
        "consistency vs availability, дай детальное обоснование "
        "финальной рекомендации с конкретными tech-stack выборами и "
        "разработай схему оркестрации между tier-сервисами для нашего "
        "конкретного use case на основе требований."
    )
    assert _looks_like_orchestration(text) is True


def test_analyze_russian_long_matches() -> None:
    text = (
        "Проанализируй три подхода к scaling KYC pipeline: "
        "horizontal sharding по user_id, read replicas с CDC, и "
        "event-driven CQRS. Сравни их по operational cost, throughput, "
        "и fault tolerance, дай рекомендацию для нашего use case."
    )
    assert _looks_like_orchestration(text) is True


def test_compare_long_matches() -> None:
    text = (
        "Сравни Postgres logical replication, Debezium CDC и Apache "
        "Pulsar для event streaming в нашем pipeline. Учти throughput, "
        "operational complexity, schema evolution, fault tolerance и "
        "стоимость поддержки. Дай развёрнутую рекомендацию с "
        "конкретными цифрами по каждому из критериев и финальным "
        "выбором подходящего варианта."
    )
    assert _looks_like_orchestration(text) is True


# ── positive matches (English) ──────────────────────────────────────────────


def test_design_english_long_matches() -> None:
    text = (
        "Design a high-throughput event-sourced architecture for a "
        "fintech KYC pipeline. Consider CQRS, saga patterns, and "
        "trade-offs around consistency vs availability. Provide "
        "concrete tech-stack recommendations with rationale, walk "
        "through failure modes, and explain how each choice impacts "
        "operational cost and developer experience over time."
    )
    assert _looks_like_orchestration(text) is True


def test_analyze_english_long_matches() -> None:
    text = (
        "Analyze three approaches to scaling our KYC pipeline: "
        "horizontal sharding by user_id, read replicas with CDC, and "
        "event-driven CQRS. Compare operational cost, throughput, "
        "and fault tolerance — recommend the best fit for our case."
    )
    assert _looks_like_orchestration(text) is True


def test_tradeoffs_english_long_matches() -> None:
    text = (
        "Walk me through the trade-offs between Postgres logical "
        "replication, Debezium CDC, and Apache Pulsar for event "
        "streaming infrastructure. Consider throughput, operational "
        "complexity, schema evolution, fault tolerance, and total "
        "cost of ownership over a 3-year horizon. Pick the best fit "
        "for our specific KYC pipeline workload and give rationale."
    )
    assert _looks_like_orchestration(text) is True


# ── negative matches: simple / short queries ────────────────────────────────


def test_short_query_skipped() -> None:
    text = "Спроектируй простую архитектуру."
    assert _looks_like_orchestration(text) is False


def test_short_english_skipped() -> None:
    text = "Design a simple architecture."
    assert _looks_like_orchestration(text) is False


def test_simple_chat_skipped() -> None:
    text = "Привет! Расскажи о себе и что ты умеешь делать прямо сейчас."
    assert _looks_like_orchestration(text) is False


def test_factual_question_long_skipped() -> None:
    """Long but no DESIGN keyword — just a factual question. The
    heuristic must NOT misfire on these (would burn planner budget)."""
    text = (
        "Какая столица Германии и какие там самые известные музеи, "
        "как лучше всего их посетить за один день, а также где "
        "поесть рядом с центром города и как добраться из аэропорта?"
    )
    assert _looks_like_orchestration(text) is False


def test_code_request_skipped() -> None:
    """Code request mentions 'design' but in context of code function;
    the heuristic isn't perfect — but the long word count + design
    keyword may match. Not asserting specific behaviour, just that
    detector doesn't crash on edge cases."""
    text = (
        "Write a Python function that takes a list of dicts and "
        "returns the sum of their 'amount' field. Handle missing keys "
        "gracefully and add type hints."
    )
    # No DESIGN/ANALYZE keyword → should be False.
    assert _looks_like_orchestration(text) is False


def test_empty_string() -> None:
    assert _looks_like_orchestration("") is False


def test_whitespace_only() -> None:
    assert _looks_like_orchestration("   \n   ") is False
