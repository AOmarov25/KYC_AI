"""LLM intent router — stage-1 regex, optional stage-2 classifier.

route(message) -> IntentResult with model_role "chat" | "coder".
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# ── coder intent patterns ─────────────────────────────────────────────────────
# Each hit adds _CONF_PER_MATCH to the coder confidence score.

_CODER_PATTERNS: list[str] = [
    r"```",  # any fenced code block
    r"Traceback \(most recent call last\)",  # Python traceback header
    r"\bSyntaxError\b",
    r"\bTypeError\b",
    r"\bAttributeError\b",
    r"\bImportError\b",
    r"\bValueError\b",
    r"\bрефактор",  # Russian "refactor"
    r"\brefactor\b",
    r"\bdocker\b",
    r"\bfastapi\b",
    r"\bsqlalchemy\b",
    r"\bpytest\b",
    r"\b(?:sql|postgresql|mysql|sqlite)\b",
    r"\bdjango\b",
    r"\bflask\b",
    r"\bnginx\b",
    r"\bkubernetes\b|\bk8s\b",
    r"\bdebug\b",
    r"\bexception\b",
    r"\bimport\s+\w+",  # Python import statement
    r"\bdef\s+\w+\s*\(",  # function definition
    r"\bclass\s+\w+",  # class definition
    r"#!(?:python|bash|sh)",  # shebang
    r"\berror\b",
]

_COMPILED: list[re.Pattern[str]] = [
    re.compile(p, re.IGNORECASE | re.DOTALL) for p in _CODER_PATTERNS
]

_CONF_PER_MATCH: float = 0.5
_CODER_THRESHOLD: float = 0.4


# ── result type ───────────────────────────────────────────────────────────────


@dataclass
class IntentResult:
    """Routing decision returned by route()."""

    model_role: str  # "chat" | "coder"
    confidence: float  # 0.0 .. 1.0
    reason: str


# ── routing function ──────────────────────────────────────────────────────────


def route(message: str) -> IntentResult:
    """Stage-1 regex routing.  Never makes network calls.

    Returns IntentResult with model_role "coder" when enough coder patterns
    are found, otherwise "chat".
    """
    matched = [p.pattern for p in _COMPILED if p.search(message)]

    if not matched:
        return IntentResult(
            model_role="chat",
            confidence=0.95,
            reason="no coder patterns detected",
        )

    confidence = min(1.0, len(matched) * _CONF_PER_MATCH)

    if confidence >= _CODER_THRESHOLD:
        return IntentResult(
            model_role="coder",
            confidence=confidence,
            reason=f"matched {len(matched)} coder pattern(s): {matched[:3]}",
        )

    return IntentResult(
        model_role="chat",
        confidence=1.0 - confidence,
        reason=f"weak coder signal ({len(matched)} pattern(s) below threshold)",
    )
