"""Intent classification — routes user messages to chat or coder model.

Uses keyword matching as a fast offline classifier.
"""

from __future__ import annotations

import re

_CODER_KEYWORDS: set[str] = {
    "код",
    "code",
    "python",
    "javascript",
    "функци",
    "function",
    "class",
    "debug",
    "fix",
    "bug",
    "error",
    "ошибк",
    "скрипт",
    "script",
    "api",
    "sql",
    "html",
    "css",
    "react",
    "docker",
    "git",
    "deploy",
    "test",
    "рефактор",
    "refactor",
    "implement",
    "реализ",
    "программ",
    "program",
    "algorithm",
    "алгоритм",
    "regex",
    "parse",
    "json",
    "yaml",
    "compile",
    "import",
    "export",
    "async",
    "await",
    "terminal",
    "bash",
    "pip",
    "npm",
}

_WORD_SPLIT = re.compile(r"[\s,.:;!?]+")


def classify_intent(text: str) -> str:
    """Return 'coder' if text looks like a coding request, else 'chat'."""
    if not text.strip():
        return "chat"
    words = {w.lower() for w in _WORD_SPLIT.split(text)}
    hits = words & _CODER_KEYWORDS
    return "coder" if len(hits) >= 1 else "chat"


# ── 3-way auto-route used by the plain-text fallback handler ─────────────
#
# Returns one of:
#   - "coder"   → delegate to /code's agentic coder loop (write + sandbox-debug)
#   - "execute" → keep the reasoning loop but force ``micro_run`` for the user's
#                 own VPS-lite (the user just asked to *run* code, not author it)
#   - "chat"    → no special routing; default reasoning loop
#
# Conservative: only fires on unambiguous phrasing. Anything fuzzy stays in
# the chat lane so we don't surprise the user by dropping into a coder
# session for a question that just *mentions* code.

_AUTO_CODER_RE: re.Pattern[str] = re.compile(
    r"(?:^|\b)("
    # Russian: write / fix / debug / refactor / implement
    # «напиши код / скрипт / функцию» — direct.
    r"напиши(?:те)?\s+(?:мне\s+|короткий\s+|небольшой\s+)?"
    r"(?:код|скрипт|программу|функци|класс|модуль|тест|регулярк)|"
    # «напиши <0-5 любых слов> код» — covers «напиши и отдебаж код»,
    # «напиши на питоне скрипт», «напиши мне быстро функцию», etc.
    r"напиши(?:те)?\s+(?:\S+\s+){0,5}"
    r"(?:код|скрипт|программу|функци|класс|модуль)|"
    # «допиши / перепиши / исправь / реализуй / рефактор»
    r"допиши\s+|"
    r"переп(?:иши|ишите)\s+|"
    r"исправ(?:ь|ьте|и)\s+(?:баг|ошибк|код|скрипт)|"
    # «отдебаж» / «отдебажь» / «отдебажить» — full word family,
    # tolerant of truncated forms.
    r"отдеба\w*|"
    r"отлад(?:ь|ьте|и|ить)\s*|"
    r"найди\s+(?:баг|ошибк)|"
    r"реализу(?:й|йте)\s+|"
    r"сдела(?:й|йте)\s+(?:скрипт|программу|код|функци)|"
    r"рефактор(?:инг|ни|ните)\s+|"
    # «(код|скрипт|программа|функция),? (который|чтобы)» — bare
    # noun phrase with a subordinate clause — unambiguous coder ask
    # («сделай / напиши / нужен» often elided in casual chat).
    r"(?:код|скрипт|программ\w+|функци\w+|алгоритм\w*)\s*,?\s+"
    r"(?:котор(?:ый|ая|ое|ые)|чтобы|для\s+того)|"
    # English
    r"write\s+(?:\S+\s+){0,5}(?:code|script|function|class|module|test|regex)|"
    r"implement\s+(?:a|the)\s+|"
    r"refactor\s+(?:this|the)\s+|"
    r"debug\s+(?:this|the|my|some|a)?\s*(?:code|script|function|program|bug)|"
    r"fix\s+(?:this\s+)?(?:bug|error|code|script)|"
    r"find\s+(?:the\s+)?(?:bug|error)|"
    # «code that / script that / function that» bare noun phrase.
    r"(?:code|script|program|function)\s+(?:that|which|to)\b"
    r")",
    re.IGNORECASE,
)

_AUTO_EXECUTE_RE: re.Pattern[str] = re.compile(
    r"(?:^|\b)("
    # Russian — explicit ``execute`` (no debug, no rewrite)
    r"запусти(?:те)?\s+(?:этот\s+|мой\s+|ниже\s+|вот\s+)?(?:код|скрипт|программу|это|команд)|"
    r"выполни(?:те)?\s+(?:этот\s+|мой\s+|ниже\s+|вот\s+)?(?:код|скрипт|программу|это|команд)|"
    r"прогони\s+(?:этот\s+|мой\s+)?(?:код|скрипт)|"
    r"посчитай\s+(?:этот\s+|мой\s+)?(?:код|скрипт)|"
    # filename-form: «запусти plot.py» / «выполни setup.sh» / etc.
    # Matches a token ending in a common script extension so that
    # naming the file directly still routes to execute mode (without
    # this clause the regex demanded the literal word «скрипт»).
    r"(?:запусти(?:те)?|выполни(?:те)?|прогони)\s+\S+\.(?:py|sh|js|ts|rb|pl|lua|R)\b|"
    # English
    r"run\s+(?:this|my|the)\s+(?:code|script|program|command)|"
    r"execute\s+(?:this|my|the)\s+(?:code|script|program|command)|"
    r"(?:run|execute)\s+\S+\.(?:py|sh|js|ts|rb|pl|lua|R)\b"
    r")",
    re.IGNORECASE,
)


def classify_code_route(text: str) -> str:
    """Classify a plain-text message for auto-routing.

    Order matters: ``execute`` wins over ``coder`` because phrases
    like "запусти и отдебажь" mention both, but the user asked us
    to bias toward the simpler verb (run-only) when ambiguous —
    actually no, ``coder`` should win in that case because debug
    requires the agentic loop. We surface ``coder`` first.
    """
    if not text.strip():
        return "chat"
    if _AUTO_CODER_RE.search(text):
        return "coder"
    if _AUTO_EXECUTE_RE.search(text):
        return "execute"
    return "chat"


# ── complexity keywords (2-tier routing in current deployment) ──────────────

_COMPLEX_KEYWORDS: set[str] = {
    "код",
    "code",
    "python",
    "javascript",
    "функция",
    "function",
    "debug",
    "отладка",
    "алгоритм",
    "algorithm",
    "рефактор",
    "refactor",
    "sql",
    "api",
    "class",
    "класс",
    "тест",
    "test",
    "deploy",
    "docker",
    "доказательство",
    "proof",
    "теорема",
    "theorem",
    "уравнение",
    "equation",
    "интеграл",
    "integral",
    "матрица",
    "matrix",
    "оптимизация",
    "optimize",
}

_MEDIUM_KEYWORDS: set[str] = {
    "объясни",
    "explain",
    "анализ",
    "analysis",
    "сравни",
    "compare",
    "почему",
    "why",
    "причина",
    "reason",
    "проанализируй",
    "analyze",
    "различия",
    "difference",
    "преимущества",
    "advantage",
    "стратегия",
    "strategy",
    "план",
    "plan",
    "рекомендация",
    "recommend",
    "обзор",
    "review",
    "суммируй",
    "summarize",
    "резюме",
    "summary",
}


# ── /onionKyc suggestion trigger ───────────────────────────────────────────
#
# Returns True when the user's plain-text query mentions darknet / Tor /
# .onion in a way that suggests they want the dedicated /onionKyc pipeline
# rather than the regular agent loop. Conservative — only fires on
# unambiguous phrasing so we don't redirect normal Tor-Network discussions.
# The handler can use this to nudge the user toward /onionKyc instead of
# attempting darknet ops in the main agent loop (which has no Tor egress).

_ONION_TRIGGER_RE: re.Pattern[str] = re.compile(
    # No leading anchor — most clauses anchor themselves with their own
    # \b or punctuation. The ``\.onion`` clause is intentionally bare so
    # phrases like ``click .onion link`` (where the dot kills \b) match.
    r"("
    # Russian — explicit darknet search verbs
    r"\bпоищи\s+(?:в\s+)?(?:торе|tor|даркнет|darknet|onion)|"
    r"\bнайди\s+(?:в\s+)?(?:торе|tor|даркнет|darknet|onion)|"
    r"\bпроверь\s+(?:в\s+)?(?:торе|tor|даркнет)|"
    r"\bпосмотри\s+(?:в\s+)?(?:торе|tor|даркнет)|"
    # Russian — explicit nouns
    r"\bдаркнет\w*|\bдаркмаркет\w*|\bонион\w*|"
    # English — verbs
    r"\bsearch\s+(?:on|in|the|via)?\s*(?:tor|onion|darknet|dark[- ]?web)|"
    r"\bcheck\s+(?:on|in|the|via)?\s*(?:tor|onion|darknet|dark[- ]?web)|"
    r"\bfind\s+(?:on|in|the|via)?\s*(?:tor|onion|darknet|dark[- ]?web)|"
    r"\bcrawl\s+(?:tor|onion|darknet|dark[- ]?web)|"
    # English — nouns
    r"\bdark[- ]?web\b|\bdarknet\b|\bdarkmarket\b|"
    # Bare .onion URL / hostname — no \b before the dot.
    r"\.onion(?:/|\b)|\btor\s+network\b|\btor\s+hidden\s+service\b"
    r")",
    re.IGNORECASE,
)


def is_darknet_trigger(text: str) -> bool:
    """Return True iff *text* unambiguously asks for darknet / Tor search.

    Used by the plain-text fallback handler to suggest /onionKyc instead
    of running the request through the regular (clearnet-only) agent loop.
    """
    if not text or not text.strip():
        return False
    return bool(_ONION_TRIGGER_RE.search(text))


def classify_complexity(text: str) -> str:
    """Return '8b' or '24b' based on query complexity.

    70B tier is currently disabled in deployment.
    """
    words = set(text.lower().split())
    if words & _COMPLEX_KEYWORDS:
        return "24b"
    if words & _MEDIUM_KEYWORDS:
        return "24b"
    return "8b"
