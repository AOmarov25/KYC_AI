"""Heuristic pre-router: decide whether a user query likely needs web search.

Runs BEFORE the LLM call. The returned :class:`AssessResult` gates how
:mod:`kycai.agents.system_prompts` (Step 5) builds the system prompt and
how the agent loop (Step 9) chooses between ``tool_choice="auto"`` and
forced tool calls.

Decision order
--------------
1. **Length cap** — truncate to 2000 chars (catastrophic-backtracking
   guard + Telegram-paste protection).
2. **likely_no** override — wins over everything, including
   ``year_mismatch``. Disarms false-positive traps like
   *"напиши функцию для парсинга новостей"* → must NOT trigger
   ``strong_yes`` on the substring "новостей".
3. **year_mismatch** — dynamic check vs ``datetime.now().year``: any
   ``20\\d{2}`` earlier than ``current_year - 1`` forces ``strong_yes``
   with reason ``year_mismatch_<year>``.
4. **strong_yes** patterns — unambiguous "needs web search right now"
   (price, weather, fx rate, released-yet).
5. **likely_yes** patterns — probably stale (today / now / recent /
   who-is-now). Agent *may* call ``web_search``.
6. **neutral** — layer-4 fallback: ``tool_choice="auto"`` lets the model
   decide.

Pure Python — no I/O, no other ``kycai.*`` imports. Safe to invoke
synchronously from the bot handler hot path.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Literal, NamedTuple

# ── public type contract ─────────────────────────────────────────────────────

SearchSignal = Literal["strong_yes", "likely_yes", "likely_no", "neutral"]


class AssessResult(NamedTuple):
    """Output of :func:`assess_search_need`.

    ``reason`` is a short tag for logging and audit counters; ``matched``
    is the original-case substring that triggered the decision (also for
    audit only — must NOT be surfaced to the model).
    """

    signal: SearchSignal
    reason: str
    matched: str


# ── 0. input length cap ──────────────────────────────────────────────────────

QUERY_LENGTH_CAP = 2_000


# ── 1. likely_no override (wins over year_mismatch + strong_yes) ─────────────
#
# Split coding-task into two independent regex scans (verbs + nouns OR
# verbs + programming-language) to avoid the catastrophic-backtracking
# risk of ``\bVERB\b.*\bNOUN\b`` on a single regex.

_CODING_VERBS = re.compile(
    r"\b(?:write|implement|refactor|debug|fix|code|build|"
    r"напиши|реализуй|отрефактори|исправь|запрограммируй|напишите)\b",
    re.IGNORECASE,
)
_CODING_NOUNS = re.compile(
    r"\b(?:function|class|method|script|program|module|algorithm|"
    r"код|программ\w*|функци\w*|класс\w*|метод\w*|скрипт\w*|алгоритм\w*)\b",
    re.IGNORECASE,
)
_PROG_LANG = re.compile(
    r"\b(?:python|javascript|js|typescript|ts|go|golang|rust|java|kotlin|"
    r"swift|php|ruby|scala|haskell|c\+\+|c#|bash|shell|sql)\b",
    re.IGNORECASE,
)


def _is_coding_task(q: str) -> tuple[str, str] | None:
    """Two independent searches + AND logic in Python (no exponential regex)."""
    verb = _CODING_VERBS.search(q)
    if verb is None:
        return None
    noun = _CODING_NOUNS.search(q)
    if noun is not None:
        return ("coding_task", f"{verb.group()}+{noun.group()}")
    lang = _PROG_LANG.search(q)
    if lang is not None:
        return ("coding_task", f"{verb.group()}+{lang.group()}")
    return None


_LIKELY_NO_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    # Russian "concept / definition" — disarms "что такое курс валют"
    (
        "concept_ru",
        re.compile(r"\b(?:что\s+такое|объясни\s+понятие|определение)\b", re.IGNORECASE),
    ),
    # Russian / English "history of X" — stems catch всех declensions
    (
        "history_ru",
        re.compile(r"\b(?:истори|развити)\w*\b", re.IGNORECASE),
    ),
    (
        "history_en",
        re.compile(r"\b(?:history\s+of|historically)\b", re.IGNORECASE),
    ),
    # "How does X work" — explanatory, not time-sensitive
    (
        "how_does_en",
        re.compile(r"\bhow\s+does\s+(?:\w+\s+){1,5}work\b", re.IGNORECASE),
    ),
    (
        "explain_how_ru",
        re.compile(r"\b(?:объясни\s+как|как\s+работает|как\s+устроен)\b", re.IGNORECASE),
    ),
    # English "explain how X ..." — catches traps like
    # "explain how bitcoin price calculation works" where the 'price'
    # keyword would otherwise fire strong_yes.
    (
        "explain_how_en",
        re.compile(r"\bexplain\s+how\b", re.IGNORECASE),
    ),
)


# ── 2. year_mismatch (dynamic) ───────────────────────────────────────────────

_YEAR_PATTERN = re.compile(r"\b(20\d{2})\b")


def _detect_year_mismatch(q: str, current_year: int) -> tuple[str, str] | None:
    """Strong signal if query mentions any year earlier than *current_year* - 1."""
    for match in _YEAR_PATTERN.finditer(q):
        year = int(match.group(1))
        if year < current_year - 1:
            return (f"year_mismatch_{year}", match.group(0))
    return None


# ── 3. strong_yes patterns ───────────────────────────────────────────────────

_STRONG_YES_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    # Crypto prices (both orders: "btc price" and "price of bitcoin")
    (
        "price_crypto_en",
        re.compile(
            r"\b(?:bitcoin|btc|ethereum|eth|solana|sol)\s+price\b"
            r"|\bprice\s+of\s+(?:bitcoin|btc|ethereum|eth|solana|sol)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "price_crypto_ru",
        re.compile(
            r"\b(?:биткоин\w*|биткойн\w*|эфир\w*|солан\w*)\s+(?:цена|курс)\b"
            r"|\b(?:цена|курс)\s+(?:биткоин\w*|биткойн\w*|эфир\w*|солан\w*)\b"
            # Latin ticker symbols inside RU phrasing: "курс ETH / BTC / SOL"
            r"|\b(?:цена|курс)\s+(?:btc|eth|sol|doge|xrp|ada|bnb)\b",
            re.IGNORECASE,
        ),
    ),
    # "Сколько стоит X" — very frequent RU price query form
    (
        "price_general_ru",
        re.compile(r"\bсколько\s+(?:сейчас\s+|сегодня\s+)?стоит\b", re.IGNORECASE),
    ),
    # Stock ticker / "price of X" where X is a 2-12 char ticker or name
    (
        "price_ticker_en",
        re.compile(r"\bprice\s+of\s+[a-z]{2,12}\b", re.IGNORECASE),
    ),
    # FX rates (RU) — extended with юань / йена / тенге / крипта
    (
        "fx_rate_ru",
        re.compile(
            r"\bкурс\s+(?:доллара|евро|рубля|юаня|фунта|йены|франка|"
            r"тенге|гривны|криптовалют\w*)\b",
            re.IGNORECASE,
        ),
    ),
    # Russian central bank / key rate
    (
        "cb_rate_ru",
        re.compile(r"\b(?:цб\s+рф|центробанк|ставка\s+цб)\b", re.IGNORECASE),
    ),
    # Weather
    (
        "weather_en",
        re.compile(r"\bweather\s+(?:in|today|tomorrow|now)\b", re.IGNORECASE),
    ),
    (
        "weather_ru",
        re.compile(r"\bпогода\s+(?:в|сейчас|сегодня|завтра)\b", re.IGNORECASE),
    ),
    # News
    (
        "news_en",
        re.compile(r"\b(?:latest|breaking)\s+news\b", re.IGNORECASE),
    ),
    (
        "news_ru",
        re.compile(r"\b(?:свежие\s+новости|последние\s+новости)\b", re.IGNORECASE),
    ),
    # "Что произошло / что случилось" — news-seeking RU
    (
        "happened_ru",
        re.compile(r"\b(?:что\s+произошло|что\s+случилось)\b", re.IGNORECASE),
    ),
    # "Вышел ли / выпустили ли / появился ли" — binary release events
    (
        "released_ru",
        re.compile(r"\b(?:вышел\s+ли|выпустили\s+ли|появился\s+ли)\b", re.IGNORECASE),
    ),
    # English equivalent: "did/has X release/launch/announce"
    (
        "released_en",
        re.compile(
            r"\b(?:did|has|have)\s+\w+\s+(?:release\w*|launch\w*|announce\w*)\b",
            re.IGNORECASE,
        ),
    ),
    # Sports
    (
        "score_en",
        re.compile(r"\bscore\s+of\s+(?:the\s+)?\w+\s+(?:game|match)\b", re.IGNORECASE),
    ),
    # Phase E.22 — explicit recency markers. Closes the gap that
    # produced the FDA-fabrication incident (2026-04-26 05:33 UTC):
    # the user asked "FDA Clinical Trial Reporting Requirements
    # после March 2026" and the classifier returned ``likely_no`` /
    # ``neutral`` because no existing pattern matched a future-date
    # cutoff marker. The model then synthesised fictitious citation
    # numbers from training data instead of escalating to web_search.
    # These triggers force ``strong_yes`` so the agent loop's
    # force_tool_use=True path fires web_search on iteration 1.
    (
        "recency_after_year_ru",
        # «после <год>», «начиная с <год>», «c <месяц> <год>» — Russian
        # "after / since / from <month> <year>" phrasings. Allow
        # English month names too — Russian sentences in the wild
        # often borrow ("после March 2026", "с September 2025").
        re.compile(
            r"\b(?:после|начиная\s+с|с)\s+"
            r"(?:"
            r"январ\w*|феврал\w*|март\w*|апрел\w*|мая|июн\w*|июл\w*|"
            r"август\w*|сентябр\w*|октябр\w*|ноябр\w*|декабр\w*|"
            r"january|february|march|april|may|june|july|august|"
            r"september|october|november|december"
            r")?\s*20\d{2}\b",
            re.IGNORECASE,
        ),
    ),
    (
        "recency_after_year_en",
        # "after <year>" / "since <year>" / "after <month> <year>"
        re.compile(
            r"\b(?:after|since|starting\s+(?:in|from))\s+"
            r"(?:january|february|march|april|may|june|july|august|"
            r"september|october|november|december)?\s*20\d{2}\b",
            re.IGNORECASE,
        ),
    ),
    # Phase E.22 — recent regulatory / standard updates without an
    # explicit year cue. Government / FDA / ISO / W3C guidance is
    # frequently revised in the past 6-12 months and the model's
    # training cutoff (~late-2024) cannot keep up.
    (
        "regulatory_update",
        re.compile(
            r"\b(?:FDA|FCC|EPA|GDPR|HIPAA|SOC\s*2|PCI[\s-]?DSS|ISO\s*\d+|"
            r"NIST\s+SP|RFC\s*\d+|регламент\w*|постановлен\w+|"
            r"распоряжен\w+|приказ\s+(?:минздрав|минфин|роскомнадзор))"
            r".{0,40}\b(?:изменени\w*|обновлен\w*|поправк\w*|новые|"
            r"updates?|amendments?|new\s+rules?|recent\s+chang\w*)\b",
            re.IGNORECASE,
        ),
    ),
)


# ── 4. likely_yes patterns ───────────────────────────────────────────────────
#
# Order matters: who_is_now_* and geo_temporal_ru come first so a query
# like "кто сейчас президент" reports who_is_now_ru, not plain now_ru.

_LIKELY_YES_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "who_is_now_en",
        re.compile(
            r"\bwho\s+is\s+(?:the\s+)?(?:current\s+)?"
            r"(?:ceo|president|prime\s+minister|chairman|director|head)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "who_is_now_ru",
        re.compile(
            r"\bкто\s+(?:сейчас\s+|нынешн\w+\s+)?"
            r"(?:президент|премьер|директор|генеральный|глава|руководитель"
            r"|мэр|губернатор|ceo|начальник|министр)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "geo_temporal_ru",
        re.compile(
            r"\bв\s+(?:россии|москве|спб|питере|петербурге)\s+сейчас\b",
            re.IGNORECASE,
        ),
    ),
    (
        "now_en",
        re.compile(r"\b(?:right\s+now|at\s+the\s+moment|currently)\b", re.IGNORECASE),
    ),
    (
        "now_ru",
        re.compile(
            r"\b(?:сейчас|в\s+данный\s+момент|на\s+сегодня|на\s+завтра)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "today_en",
        re.compile(r"\btoday['\u2019]?s\b", re.IGNORECASE),
    ),
    (
        "recent_en",
        re.compile(r"\b(?:recent|recently|latest)\b", re.IGNORECASE),
    ),
    (
        "recent_ru",
        re.compile(r"\b(?:недавно|только\s+что|буквально)\b", re.IGNORECASE),
    ),
)


# ── public API ───────────────────────────────────────────────────────────────


def assess_search_need(query: str, *, now: datetime | None = None) -> AssessResult:
    """Classify *query* into one of four search-need signals.

    Parameters
    ----------
    query:
        User-provided text. Truncated to :data:`QUERY_LENGTH_CAP` before
        pattern matching to bound regex cost and protect against
        catastrophic backtracking on long pastes.
    now:
        Override "current time" for tests. Defaults to ``datetime.now()``
        so the dynamic year-mismatch check works in production without
        ceremony.

    Returns
    -------
    AssessResult
        NamedTuple of ``(signal, reason, matched)``. ``signal`` is a
        :data:`SearchSignal` Literal; ``reason`` is a short tag for
        logging; ``matched`` holds the original-case substring that
        triggered the decision (audit only — never forward to the LLM).
    """
    if len(query) > QUERY_LENGTH_CAP:
        query = query[:QUERY_LENGTH_CAP]
    q = query.strip()

    # 1. likely_no override wins over everything else.
    if ct := _is_coding_task(q):
        return AssessResult("likely_no", ct[0], ct[1])
    for reason, pat in _LIKELY_NO_PATTERNS:
        m = pat.search(q)
        if m is not None:
            return AssessResult("likely_no", reason, m.group(0))

    # 2. year_mismatch — dynamic vs current_year.
    current_year = (now or datetime.now()).year
    if ym := _detect_year_mismatch(q, current_year):
        return AssessResult("strong_yes", ym[0], ym[1])

    # 3. strong_yes patterns.
    for reason, pat in _STRONG_YES_PATTERNS:
        m = pat.search(q)
        if m is not None:
            return AssessResult("strong_yes", reason, m.group(0))

    # 4. likely_yes patterns.
    for reason, pat in _LIKELY_YES_PATTERNS:
        m = pat.search(q)
        if m is not None:
            return AssessResult("likely_yes", reason, m.group(0))

    # 5. neutral fallback — let tool_choice="auto" decide downstream.
    return AssessResult("neutral", "no_match", "")
