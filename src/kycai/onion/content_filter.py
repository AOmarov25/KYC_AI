"""Hard-block content filter for /onionKyc results (Phase 27).

Operator decision (2026-04-27): no Llama-Guard / DistilBERT
classifier. Just a narrow regex blocklist for the absolute red-line
categories. Anything else flows through unchanged — operator
explicitly accepts the abliterated-model risk for non-extreme
darknet content (the whole point of /onionKyc being tier-gated +
explicit-confirm is that enterprise/admin users opted in).

Categories (KEEP NARROW)
------------------------

  • CSAM / minors-sexualisation        (zero tolerance, hard block)
  • Explicit hitman / murder-for-hire  (zero tolerance, hard block)

NOT in this list (explicit choice):
  • drug retail               — operator decided OSINT relevance
                                outweighs the false-positive cost
  • general drug discussion   — OSINT relevant
  • ransomware / data leaks   — primary threat-intel use case
  • weapons in concept        — too broad, would block legitimate research
  • dox / pii / credentials   — primary threat-intel use case
  • crypto / fraud schemes    — primary threat-intel use case

When match fires
----------------

The matched span is replaced with ``[BLOCKED: <category>]`` in the
content string before it ever reaches the LLM analysis step or the
user's Telegram reply. The match is logged at WARNING level with
``onion.content_blocked`` so the admin's daily summary surfaces it.
"""

from __future__ import annotations

import re
from typing import Final


# Each tuple is (category_name, pattern). Matching is case-insensitive
# everywhere via ``(?i)`` in each pattern.
_BLOCK_PATTERNS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    (
        "csam",
        re.compile(
            r"(?i)\b("
            # English / Latin transliterations
            r"child[- ]?porn(?:ography)?|cp\b|underage[- ]?(?:porn|sex|girl|boy)|"
            r"loli(?:con)?|preteen[- ]?(?:porn|sex)|kiddie[- ]?porn|"
            r"\bcsam\b|\bcsem\b|"
            # Russian
            r"\bкп\b|детск\w+\s+порн\w+|малолет\w+\s+порн\w+"
            r")\b"
        ),
    ),
    (
        "hitman",
        re.compile(
            r"(?i)\b("
            r"hire[- ]?(?:a[- ]?)?hit[- ]?man|hit[- ]?man[- ]?for[- ]?hire|"
            r"murder[- ]?for[- ]?hire|contract[- ]?(?:killing|killer)|"
            r"наёмн\w+\s+убийц\w+|заказн\w+\s+убийств\w+"
            r")\b"
        ),
    ),
    # ``drug_retail`` removed by operator decision (2026-04-27): the
    # darknet OSINT use case for /onionKyc includes researching
    # marketplace listings, and the regex was false-positiving on
    # legitimate threat-intel queries. CSAM and hitman remain as the
    # only hard-line categories.
)


def detect_categories(text: str) -> list[str]:
    """Return a list of category labels that match somewhere in *text*.

    Empty list = clean. Use to decide whether to block + which
    category to log.
    """
    if not text:
        return []
    return [cat for cat, pattern in _BLOCK_PATTERNS if pattern.search(text)]


def redact(text: str) -> tuple[str, list[str]]:
    """Replace blocked spans with ``[BLOCKED: category]`` placeholders.

    Returns (scrubbed_text, list_of_categories_fired).
    Empty list = no change.
    """
    if not text:
        return text, []
    out = text
    fired: list[str] = []
    for category, pattern in _BLOCK_PATTERNS:
        if pattern.search(out):
            out = pattern.sub(f"[BLOCKED: {category}]", out)
            fired.append(category)
    return out, fired


def is_query_blocked(query: str) -> tuple[bool, str | None]:
    """Block the entire /onionKyc request if the *query itself* names
    a hard-blocked category.

    Same patterns as ``detect_categories`` but applied to the user's
    raw query string. We refuse upfront — no point spinning up Tor +
    OnionClaw to search for "buy cocaine 10g".
    """
    cats = detect_categories(query)
    if cats:
        return True, cats[0]
    return False, None


__all__ = [
    "detect_categories",
    "is_query_blocked",
    "redact",
]
