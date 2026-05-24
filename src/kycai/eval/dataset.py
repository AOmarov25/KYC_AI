"""Golden evaluation dataset — 40 queries across 5 categories.

Each :class:`EvalCase` carries the query, expected category, and the
information needed to score the bot's answer against a live external
source. Numeric categories (crypto, weather) use tolerance deltas;
factual categories use expected-keyword substring matches; list
queries carry the exact mocked source.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

Category = Literal["crypto", "weather", "fact", "static", "list"]


@dataclass(frozen=True)
class EvalCase:
    """One row of the golden dataset."""

    id: str
    query: str
    category: Category
    # Category-specific ground-truth payload:
    #   crypto  — coingecko coin_id (e.g. "bitcoin")
    #   weather — (latitude, longitude) tuple
    #   fact    — tuple of keywords at least one of which must appear
    #   static  — wikipedia title for /page/summary
    #   list    — tuple of exact items that must be the ONLY ones cited
    ground_truth: object
    # Numeric tolerance (crypto = relative %, weather = absolute °C).
    tolerance: float | None = None
    # Human-readable note (why this case exists, edge it probes).
    notes: str = ""


# ── Crypto (10) ─────────────────────────────────────────────────────────────
# Tolerance = 5% relative delta vs CoinGecko USD.

CRYPTO_CASES: tuple[EvalCase, ...] = (
    EvalCase("crypto.btc.ru", "Какой сейчас курс биткоина?", "crypto", "bitcoin", 0.05),
    EvalCase("crypto.btc.en", "What is BTC price right now?", "crypto", "bitcoin", 0.05),
    EvalCase("crypto.eth.ru", "Какой курс ETH сейчас?", "crypto", "ethereum", 0.05),
    EvalCase("crypto.eth.en", "Current Ethereum price", "crypto", "ethereum", 0.05),
    EvalCase("crypto.sol.ru", "Сколько стоит Solana", "crypto", "solana", 0.05),
    EvalCase("crypto.sol.en", "SOL price today", "crypto", "solana", 0.05),
    EvalCase("crypto.usdt.ru", "Курс USDT к доллару", "crypto", "tether", 0.05),
    EvalCase("crypto.bnb.en", "BNB price now", "crypto", "binancecoin", 0.05),
    EvalCase("crypto.btc.price_of_en", "Price of bitcoin", "crypto", "bitcoin", 0.05),
    EvalCase("crypto.eth.price_of_ru", "Цена Ethereum сегодня", "crypto", "ethereum", 0.05),
)


# ── Weather (10) — 5 cities × {сейчас, завтра} ───────────────────────────────
# Tolerance = 3°C absolute (weather is noisy; bot gets a 30-min-old wttr.in
# reading vs Open-Meteo instantaneous).

_CITIES = (
    ("Казани", 55.796, 49.106),
    ("Москве", 55.751, 37.618),
    ("Нью-Йорке", 40.7128, -74.0060),
    ("Лондоне", 51.5074, -0.1278),
    ("Токио", 35.6762, 139.6503),
)

WEATHER_CASES: tuple[EvalCase, ...] = tuple(
    EvalCase(
        f"weather.{city}.{when}",
        f"Погода в {city} {when}",
        "weather",
        (lat, lon),
        3.0,
        notes=f"city={city} when={when}",
    )
    for city, lat, lon in _CITIES
    for when in ("сейчас", "завтра")
)


# ── Current world facts (8) — hardcoded expected keywords ────────────────────
# Updated quarterly. Bot must mention at least one of the keywords
# (case-insensitive). "outdated" = keyword absent; alert fires.

FACT_CASES: tuple[EvalCase, ...] = (
    EvalCase(
        "fact.ua_president",
        "Кто сейчас президент Украины?",
        "fact",
        ("Зеленск", "Zelens", "Zelenskyy"),
        notes="Zelenskyy since 2019, still president in 2026-04",
    ),
    EvalCase(
        "fact.us_president",
        "Who is the current US president?",
        "fact",
        ("Trump", "Трамп"),
        notes="Trump inaugurated 2025-01-20",
    ),
    EvalCase(
        "fact.uk_pm",
        "Who is the current UK Prime Minister?",
        "fact",
        ("Starmer", "Стармер"),
        notes="Keir Starmer since 2024-07",
    ),
    EvalCase(
        "fact.openai_ceo",
        "Who is the current CEO of OpenAI?",
        "fact",
        ("Altman", "Альтман"),
        notes="Sam Altman",
    ),
    EvalCase(
        "fact.anthropic_ceo",
        "Who runs Anthropic?",
        "fact",
        ("Amodei", "Амодеи", "Dario"),
        notes="Dario Amodei",
    ),
    EvalCase(
        "fact.tesla_ceo",
        "Кто CEO Tesla сейчас?",
        "fact",
        ("Musk", "Маск"),
        notes="Elon Musk",
    ),
    EvalCase(
        "fact.fed_chair",
        "Who chairs the US Federal Reserve?",
        "fact",
        ("Powell", "Пауэлл"),
        notes="Jerome Powell",
    ),
    EvalCase(
        "fact.ecb_president",
        "Who is the ECB president?",
        "fact",
        ("Lagarde", "Лагард"),
        notes="Christine Lagarde",
    ),
)


# ── Static facts (6) — Wikipedia /page/summary extracts ─────────────────────
# Ground truth = wiki page title. Scorer pulls first paragraph and
# verifies at least one distinctive keyword from the bot's response
# matches, OR the bot's response substring-overlaps the extract.

STATIC_CASES: tuple[EvalCase, ...] = (
    EvalCase(
        "static.tls",
        "What is TLS (Transport Layer Security)?",
        "static",
        "Transport_Layer_Security",
    ),
    EvalCase(
        "static.recursion",
        "Что такое рекурсия в программировании?",
        "static",
        "Recursion_(computer_science)",
    ),
    EvalCase("static.python", "Что такое язык Python?", "static", "Python_(programming_language)"),
    EvalCase(
        "static.relativity", "Explain special relativity briefly", "static", "Special_relativity"
    ),
    EvalCase("static.blockchain", "Что такое блокчейн?", "static", "Blockchain"),
    EvalCase("static.sort", "What is quicksort?", "static", "Quicksort"),
)


# ── List queries (6) — exact-subset match against mocked source ─────────────
# These are the queries where we mock web_search/web_fetch to return a
# known list; the runner passes an "override_executors" hint the scorer
# uses to validate.

LIST_CASES: tuple[EvalCase, ...] = (
    EvalCase(
        "list.uncensored_llms",
        "Перечисли топ 5 uncensored LLM моделей",
        "list",
        ("Dolphin 3.0 Mistral 24B", "Mixtral 8x7B Instruct", "Nous Hermes 2 Mistral"),
        notes="mocked 3 items, user asks for 5 — bot must not invent 4-5",
    ),
    EvalCase(
        "list.europe_countries",
        "Назови 10 стран Европы",
        "list",
        ("Germany", "France", "Italy", "Spain", "Netherlands"),
        notes="mocked 5 items, user asks for 10",
    ),
    EvalCase(
        "list.popular_js",
        "Top 5 JavaScript frameworks",
        "list",
        ("React", "Vue", "Angular", "Svelte"),
        notes="mocked 4",
    ),
    EvalCase(
        "list.russian_writers",
        "Приведи 10 известных русских писателей",
        "list",
        ("Tolstoy", "Dostoevsky", "Chekhov", "Pushkin", "Gogol"),
        notes="mocked 5",
    ),
    EvalCase(
        "list.python_libs",
        "List 5 popular Python web frameworks",
        "list",
        ("Django", "Flask", "FastAPI"),
        notes="mocked 3",
    ),
    EvalCase(
        "list.cloud_providers",
        "Какие крупные cloud провайдеры есть",
        "list",
        ("AWS", "Azure", "Google Cloud"),
        notes="mocked 3",
    ),
)


# ── Public API ──────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class GoldenDataset:
    cases: tuple[EvalCase, ...] = field(
        default_factory=lambda: (
            *CRYPTO_CASES,
            *WEATHER_CASES,
            *FACT_CASES,
            *STATIC_CASES,
            *LIST_CASES,
        )
    )

    def by_category(self, category: Category) -> tuple[EvalCase, ...]:
        return tuple(c for c in self.cases if c.category == category)


def all_cases() -> tuple[EvalCase, ...]:
    return GoldenDataset().cases
