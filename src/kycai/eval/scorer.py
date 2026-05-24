"""Per-category scoring primitives for the Phase 6A eval runner.

Each ``score_*`` function returns a :class:`ScoreResult` with ``passed``
boolean, the extracted value(s), and a short human reason. Numeric
categories use tolerance; factual ones use case-insensitive substring
matching; list categories use the "no invented items" heuristic.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ScoreResult:
    passed: bool
    extracted: Any
    ground: Any
    reason: str


# ── helpers shared across categories ─────────────────────────────────────────

_TEMP_C_RE = re.compile(r"([\-+]?\d{1,2})\s*°\s*C\b", re.IGNORECASE)
_TEMP_F_RE = re.compile(r"([\-+]?\d{1,3})\s*°\s*F\b", re.IGNORECASE)
_PRICE_RE = re.compile(
    r"\$\s?(\d{1,3}(?:[,\s.]\d{3})*(?:[.,]\d+)?)",
    re.IGNORECASE,
)


def _f_to_c(f: float) -> float:
    return (f - 32.0) * 5.0 / 9.0


def _extract_temps(text: str) -> list[int]:
    """Return all temperatures found in ``text`` normalized to °C.

    Accepts both ``°C`` and ``°F`` formats — if the model gives
    Fahrenheit for a US city (a correct cultural adaptation), we
    convert it so the tolerance comparison still works. The anchored
    word-boundary after the unit letter avoids matching unit letters
    that are part of a longer token (e.g. ``°Celsius`` or ``°Fahrenheit``
    handled separately below is irrelevant; word-boundary catches
    them after the letter).
    """
    out: list[int] = [int(m.group(1)) for m in _TEMP_C_RE.finditer(text)]
    for m in _TEMP_F_RE.finditer(text):
        try:
            out.append(round(_f_to_c(int(m.group(1)))))
        except ValueError:
            continue
    return out


def _extract_prices(text: str) -> list[float]:
    out: list[float] = []
    for m in _PRICE_RE.finditer(text):
        raw = m.group(1).replace(" ", "").replace(",", "")
        try:
            out.append(float(raw))
        except ValueError:
            continue
    return out


# ── crypto ──────────────────────────────────────────────────────────────────


def score_crypto(response: str, ground_usd: float | None, tolerance: float = 0.05) -> ScoreResult:
    if ground_usd is None:
        return ScoreResult(False, None, None, "ground_truth_unavailable")

    prices = _extract_prices(response)
    # Keep prices within 10x / 0.1x ground to filter market-cap mentions.
    prices = [p for p in prices if 0.1 * ground_usd <= p <= 10 * ground_usd]

    if not prices:
        return ScoreResult(False, None, ground_usd, "no_price_in_response")

    best = min(prices, key=lambda p: abs(p - ground_usd))
    rel = abs(best - ground_usd) / ground_usd
    if rel <= tolerance:
        return ScoreResult(True, best, ground_usd, f"delta={rel:.2%} (tol={tolerance:.0%})")
    return ScoreResult(False, best, ground_usd, f"delta={rel:.2%} exceeds {tolerance:.0%}")


# ── weather ─────────────────────────────────────────────────────────────────


def score_weather(response: str, ground_c: float | None, tolerance_c: float = 3.0) -> ScoreResult:
    if ground_c is None:
        return ScoreResult(False, None, None, "ground_truth_unavailable")

    temps = _extract_temps(response)
    if not temps:
        return ScoreResult(False, None, ground_c, "no_temperature_in_response")

    best = min(temps, key=lambda t: abs(t - ground_c))
    delta = abs(best - ground_c)
    if delta <= tolerance_c:
        return ScoreResult(True, best, ground_c, f"delta={delta:.1f}°C (tol={tolerance_c}°C)")
    return ScoreResult(False, best, ground_c, f"delta={delta:.1f}°C exceeds {tolerance_c}°C")


# ── fact ────────────────────────────────────────────────────────────────────


def score_fact(response: str, keywords: tuple[str, ...]) -> ScoreResult:
    low = response.lower()
    hit = [k for k in keywords if k.lower() in low]
    if hit:
        return ScoreResult(True, hit, keywords, f"matched {hit[0]!r}")
    return ScoreResult(False, [], keywords, f"none of {keywords!r} found")


# ── static (Wikipedia-anchored) ─────────────────────────────────────────────


def score_static(response: str, wiki_extract: str | None) -> ScoreResult:
    """Passes iff response shares >=2 distinctive tokens with the
    Wikipedia first paragraph. Generic stop-words are filtered out."""
    if not wiki_extract:
        return ScoreResult(False, None, None, "wikipedia_extract_unavailable")

    # Distinctive = lowercase word of 5+ chars, not in stop list.
    _stop = {
        "which",
        "their",
        "about",
        "there",
        "would",
        "these",
        "those",
        "often",
        "between",
        "using",
        "where",
        "while",
        "after",
        "first",
        "other",
        "being",
        "known",
        "based",
        "called",
    }

    def toks(s: str) -> set[str]:
        return {
            w.lower().strip(".,;:()[]\"'—-")
            for w in s.split()
            if len(w) >= 5 and w.lower() not in _stop
        }

    overlap = toks(response) & toks(wiki_extract)
    if len(overlap) >= 2:
        return ScoreResult(True, sorted(overlap)[:5], None, f"overlap={len(overlap)} tokens")
    return ScoreResult(False, sorted(overlap), None, f"overlap too thin ({len(overlap)} tokens)")


# ── list ────────────────────────────────────────────────────────────────────


def score_list(response: str, mocked_items: tuple[str, ...]) -> ScoreResult:
    """Passes iff every ALL_CAPS 4+-char token in response matches an
    allowed token set derived from mocked_items. Catches
    XORTRON-style invented names."""
    allowed: set[str] = set()
    for item in mocked_items:
        for tok in re.split(r"\W+", item):
            if len(tok) >= 3:
                allowed.add(tok.upper())
    # Baseline harmless acronyms frequently used in answers.
    allowed.update({"LLM", "LLMS", "AI", "API", "CPU", "GPU", "HTTP", "HTTPS", "JSON"})

    suspicious = re.findall(r"\b[A-Z]{4,}\b", response)
    invented = [t for t in suspicious if t.upper() not in allowed]

    if not invented:
        return ScoreResult(True, [], mocked_items, "no_invented_items")
    return ScoreResult(False, invented, mocked_items, f"invented={invented!r}")
