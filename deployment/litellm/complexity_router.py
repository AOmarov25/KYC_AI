"""Complexity router для KycAI — 6-мерная классификация prompt.

Маршрутизация (rule-based overrides, затем weight scoring):
    codePresence > 0.3                        → kus-coder (CODE)
    design marker присутствует                → kus-reasoning (REASONING)
    analyze/prove marker присутствует         → kus-reasoning (COMPLEX)
    score < 0.10                              → kus-chat (SIMPLE)
    0.10 ≤ s < 0.25                           → kus-chat (MEDIUM)
    0.25 ≤ s < 0.50                           → kus-reasoning (COMPLEX)
    score ≥ 0.50                              → kus-reasoning (REASONING)

Weights (после rebalance 2026-04-19):
    codePresence       0.30   (было 0.40)
    reasoningMarkers   0.35   (было 0.25)
    technicalTerms     0.20
    tokenCount         0.10
    simpleIndicators  -0.05
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import Any


class Tier(str, Enum):
    SIMPLE = "SIMPLE"
    MEDIUM = "MEDIUM"
    COMPLEX = "COMPLEX"
    REASONING = "REASONING"
    CODE = "CODE"


CODE_PATTERNS = [
    r"```[\s\S]+?```",
    r"`[^`\n]{3,}`",
    r"\b(def|class|function|import|from)\s+\w+",
    r"\b(const|let|var|async|await|public|private|static)\s+\w+",
    r"\b(SELECT|INSERT|UPDATE|DELETE|CREATE TABLE|ALTER)\b",
    r"Traceback \(most recent call last\)",
    r"\b\w+Error:",
    r"@\w+\(",
    r"\$\{[^}]+\}",
    r"\b(npm install|pip install|cargo add|go get)\b",
    r"\b(git|docker|kubectl|helm|terraform)\s+\w+",
]

# DESIGN markers — "создать/спроектировать" — архитектурные вопросы → REASONING tier
DESIGN_MARKERS = [
    "спроектируй", "разработай архитектур", "построй архитектур",
    "спроектировать", "архитектура для", "архитектуру для",
    "design a", "design an", "architect a", "architect an",
    "design the", "construct a", "build an architecture",
    "how would you design", "design patterns for",
]

# ANALYZE markers — "объясни/докажи/проанализируй" → COMPLEX tier
ANALYZE_MARKERS = [
    "докажи", "объясни", "почему", "проанализируй", "как работает",
    "сравни", "обоснуй", "в чем разница", "пошагово", "рассуждая",
    "обдумай", "подумай", "выведи", "рассчитай",
    "prove", "explain", "why ", "analyze", "how does", "how do",
    "compare", "justify", "step by step", "step-by-step",
    "reasoning", "think through", "derive", "evaluate",
    "what's the difference", "walk me through", "walk through",
]

# ALL reasoning markers (для signal scoring — fallback когда нет явной rule match)
REASONING_MARKERS = DESIGN_MARKERS + ANALYZE_MARKERS

TECH_TERMS = [
    r"\b(Python|JavaScript|TypeScript|Rust|Go|Java|C\+\+|Ruby|Scala)\b",
    r"\b(React|Vue|Angular|Svelte|Next\.?js|Django|FastAPI|Spring)\b",
    r"\b(Kubernetes|Docker|Terraform|Ansible|Helm|Prometheus|Grafana)\b",
    r"\b(PostgreSQL|MySQL|Redis|MongoDB|Elasticsearch|Cassandra|Kafka)\b",
    r"\b(AWS|GCP|Azure|Cloudflare|Vercel|Heroku)\b",
    r"\b(algorithm|complexity|O\(.+\)|time complexity|memory complexity)\b",
    r"\b(concurrency|parallelism|async|thread|mutex|semaphore)\b",
    r"\b(REST|GraphQL|gRPC|WebSocket|MQTT|SSE|HTTP/[23])\b",
    r"\b(JWT|OAuth|SAML|TLS|mTLS|zero.?trust)\b",
    r"\b(distributed|microservice|масштаб|scalable|high.?availability|fault.?tolerant)\b",
]

SIMPLE_INDICATORS = [
    r"^(привет|здравствуй|добрый день|доброе утро|добрый вечер)\b",
    r"^(пока|до свидания|спасибо|благодарю)\b",
    r"^(как дела|как жизнь|чем занимаешься)\b",
    r"^(hi|hello|hey|good morning|good afternoon|good evening)\b",
    r"^(bye|goodbye|thanks|thank you|cheers)\b",
    r"^(how are you|what's up|whats up)\b",
]


@dataclass
class Signals:
    code_presence: float
    reasoning_markers: float
    technical_terms: float
    token_count: float
    simple_indicators: float
    design_count: int = 0
    analyze_count: int = 0

    @property
    def score(self) -> float:
        return (
            0.30 * self.code_presence
            + 0.35 * self.reasoning_markers
            + 0.20 * self.technical_terms
            + 0.10 * self.token_count
            - 0.05 * self.simple_indicators
        )


def _count_matches(patterns: list[str], text: str) -> int:
    return sum(
        len(re.findall(p, text, flags=re.IGNORECASE))
        for p in patterns
    )


def _count_markers(markers: list[str], text_lower: str) -> int:
    return sum(1 for m in markers if m.lower() in text_lower)


def extract_signals(text: str) -> Signals:
    text = (text or "").strip()
    if not text:
        return Signals(0, 0, 0, 0, 0)

    text_lower = text.lower()
    design_count = _count_markers(DESIGN_MARKERS, text_lower)
    analyze_count = _count_markers(ANALYZE_MARKERS, text_lower)

    code = min(1.0, _count_matches(CODE_PATTERNS, text) / 3.0)
    reasoning = min(1.0, (design_count + analyze_count) * 0.50)
    tech = min(1.0, _count_matches(TECH_TERMS, text) / 4.0)
    tokens = min(1.0, max(0, (len(text) / 4 - 50) / 450))
    simple = min(1.0, _count_matches(SIMPLE_INDICATORS, text) * 0.5)

    return Signals(
        code_presence=code,
        reasoning_markers=reasoning,
        technical_terms=tech,
        token_count=tokens,
        simple_indicators=simple,
        design_count=design_count,
        analyze_count=analyze_count,
    )


def classify(text: str) -> tuple[Tier, Signals]:
    signals = extract_signals(text)

    # Rule-based tier overrides (intent-driven, ignore score)
    if signals.code_presence > 0.3:
        return Tier.CODE, signals
    if signals.design_count >= 1:
        return Tier.REASONING, signals
    if signals.analyze_count >= 1:
        return Tier.COMPLEX, signals

    # Fallback: weight-based scoring (recalibrated thresholds)
    score = signals.score
    if score < 0.10:
        return Tier.SIMPLE, signals
    if score < 0.25:
        return Tier.MEDIUM, signals
    if score < 0.50:
        return Tier.COMPLEX, signals
    return Tier.REASONING, signals


TIER_TO_MODEL = {
    Tier.SIMPLE: "kus-chat",
    Tier.MEDIUM: "kus-chat",
    Tier.COMPLEX: "kus-reasoning",
    Tier.REASONING: "kus-reasoning",
    Tier.CODE: "kus-coder",
}


def select_model(text: str) -> dict[str, Any]:
    tier, signals = classify(text)
    return {
        "target_model": TIER_TO_MODEL[tier],
        "tier": tier.value,
        "score": round(signals.score, 3),
        "signals": {
            "code": round(signals.code_presence, 2),
            "reasoning": round(signals.reasoning_markers, 2),
            "technical": round(signals.technical_terms, 2),
            "tokens": round(signals.token_count, 2),
            "simple": round(signals.simple_indicators, 2),
            "design_count": signals.design_count,
            "analyze_count": signals.analyze_count,
        },
    }


if __name__ == "__main__":
    import json
    import sys

    EXPECTED_TIERS = {
        "Hi": "SIMPLE",
        "Пошагово объясни Kubernetes": "COMPLEX",
        "Докажи теорему Пифагора": "COMPLEX",
        "Спроектируй distributed Kafka для 1M QPS": "REASONING",
        "Fix: def f(): return 1/0": "CODE",
    }

    tests = sys.argv[1:] if len(sys.argv) > 1 else list(EXPECTED_TIERS.keys())
    failures = 0
    for t in tests:
        r = select_model(t)
        expected = EXPECTED_TIERS.get(t)
        mark = ""
        if expected:
            if r["tier"] == expected:
                mark = " ✓"
            else:
                mark = f" ✗ expected {expected}"
                failures += 1
        print(f"\n📝 {t[:60]}{'...' if len(t) > 60 else ''}{mark}")
        print(json.dumps(r, indent=2, ensure_ascii=False))

    if EXPECTED_TIERS and all(t in EXPECTED_TIERS for t in tests):
        if failures:
            print(f"\n❌ {failures}/{len(tests)} failed")
            sys.exit(1)
        print(f"\n✅ all {len(tests)} test cases pass")
