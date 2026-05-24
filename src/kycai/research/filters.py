"""Source-filter pipeline between provider output and the user-visible
source bubble — research-deep-overhaul Phase B.

Three stages, all pure (no I/O), all unit-testable:

1. ``apply_blacklist`` — drop by host or path regex. Defends against
   the real failure mode we observed on 2026-04-27: SearXNG returning
   thothub / brazzers / elakiri / Gmail-help for a Cyrillic Kant query
   when its main engines were 429-suspended.
2. ``apply_entity_gate`` — drop unless at least one ``session.entities``
   string appears in title+snippet+url (case-insensitive,
   transliteration-tolerant). The transliteration table covers the
   common case (Кант↔Kant, Кёнигсберг↔Königsberg/Konigsberg/Kaliningrad)
   so a Russian-language session still keeps English-language Wikipedia
   sources about the same topic.
3. ``rerank`` — cheap score (no embeddings): boost academic hosts,
   boost entity hits in title, demote SEO patterns. Returns the same
   list sorted descending, capped to ``max_results``.

All three accept the same ``list[SearchResult]`` and return a filtered
list. The orchestrator chains them in ``collect_sources_for_plan``.

Each stage logs a single ``research.filter.<name>`` line with input
and output sizes so we can diff before/after in production.
"""

from __future__ import annotations

import re
import unicodedata
from urllib.parse import urlparse

import structlog

from kycai.tools.search import SearchResult

log = structlog.get_logger(__name__)


# ── blacklist ────────────────────────────────────────────────────────────────

# Hosts (or host suffixes) that should NEVER reach the user. Curated from
# the 2026-04-27 incident plus generic SEO / adult patterns. Matching is
# done by suffix on the registered domain — `*.thothub.org` and
# `thothub.media` both block.
_BLACKLIST_HOSTS: tuple[str, ...] = (
    # adult / scraper sites that pollute SEO results
    "thothub.org", "thothub.media", "thothub.tv", "thothub.is",
    "thothub.to", "thothub.ch", "thothub.com",
    "brazzers.com", "pornhub.com", "xvideos.com", "xnxx.com",
    "xhamster.com", "redtube.com", "youporn.com", "spankbang.com",
    "theporndude.com",
    # forum-spam aggregators known to dominate Cyrillic SEO bottom-results
    "elakiri.com",
    # generic-help spam picked up via shallow keyword match
    "support.google.com", "answers.com",
    # entertainment indices that returned for "Kant" via word-stem matches
    "imdb.com", "moviefone.com", "justwatch.com", "wikizilla.org",
    "ultra.fandom.com", "cinema.de", "telerama.fr", "telestar.fr",
    "programme-tv.com", "canalplus.com",
    # AI-music / art generators that returned for "Kant"
    "suno.com", "sunocc.com", "iapertutti.it", "festamaurizio.it",
    "punto-informatico.it", "ashampoo.com", "passionestrumenti.it",
    "ilsoftware.it",
    # phone-directory / area-code SEO
    "soccerphile.com", "dialcode.org", "techchamp.co.za",
    "codes-sa.co.za", "prokerala.com", "voys.co.za", "mzansitaal.co.za",
    # Bing-related-searches SEO
    "geekchamp.com", "macmyths.com", "icrossing.com",
    "freeseoauditservices.com", "seroundtable.com", "serpapi.com",
)


_BLACKLIST_PATH_RE = re.compile(
    r"/(porn|adult|xxx|escort|18plus|sexcam|onlyfans|leaked)/",
    re.IGNORECASE,
)

# Adult/SEO terms anywhere in the path, even outside a trailing-slash
# bucket (e.g. ``/category/porn-leaked``).
_BLACKLIST_TERM_RE = re.compile(
    r"\b(porn|brazzers|onlyfans|escort|webcam-?girls?|nudes?)\b",
    re.IGNORECASE,
)


def _registered_host(url: str) -> str:
    try:
        host = urlparse(url).netloc.lower()
    except Exception:  # noqa: BLE001
        return ""
    if not host:
        return ""
    if ":" in host:
        host = host.split(":", 1)[0]
    if host.startswith("www."):
        host = host[4:]
    return host


def _is_blacklisted_host(host: str) -> bool:
    if not host:
        return False
    for bad in _BLACKLIST_HOSTS:
        if host == bad or host.endswith("." + bad):
            return True
    return False


def is_blacklisted(result: SearchResult) -> bool:
    """True if *result* should be dropped before any further processing."""
    host = _registered_host(result.url)
    if _is_blacklisted_host(host):
        return True
    try:
        path = urlparse(result.url).path or ""
    except Exception:  # noqa: BLE001
        path = ""
    if _BLACKLIST_PATH_RE.search(path):
        return True
    if _BLACKLIST_TERM_RE.search(path):
        return True
    return False


def apply_blacklist(results: list[SearchResult]) -> list[SearchResult]:
    out = [r for r in results if not is_blacklisted(r)]
    if len(out) != len(results):
        log.info(
            "research.filter.blacklist",
            input=len(results),
            output=len(out),
            dropped=len(results) - len(out),
        )
    return out


# ── entity gate ──────────────────────────────────────────────────────────────

# Hand-curated transliteration pairs. We don't try to be exhaustive; we
# just want common subjects of /research queries to round-trip between
# Cyrillic and Latin (so Russian-session entity «Иммануил Кант» also
# matches an English Wikipedia article titled «Immanuel Kant»).
_TRANSLIT_PAIRS: tuple[tuple[str, str], ...] = (
    ("кант", "kant"),
    ("иммануил", "immanuel"),
    ("кёнигсберг", "königsberg"),
    ("кёнигсберг", "konigsberg"),
    ("кёнигсберг", "koenigsberg"),
    ("кёнигсберг", "kaliningrad"),
    ("кенигсберг", "königsberg"),
    ("кенигсберг", "konigsberg"),
    ("альбертина", "albertina"),
    ("гердер", "herder"),
    ("гёте", "goethe"),
    ("гете", "goethe"),
    ("ньютон", "newton"),
    ("шопенгауэр", "schopenhauer"),
    ("гегель", "hegel"),
    ("фихте", "fichte"),
    ("шеллинг", "schelling"),
    ("ницше", "nietzsche"),
    ("россия", "russia"),
    ("москва", "moscow"),
    ("лондон", "london"),
    ("берлин", "berlin"),
    ("париж", "paris"),
)


def _normalise(s: str) -> str:
    """Lower-case, strip diacritics, collapse whitespace."""
    s = s.lower()
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _entity_variants(entity: str) -> set[str]:
    """Generate cheap variants of an entity for lookup: original, lower
    + diacritic-stripped, and the chained Cyrillic↔Latin transliteration
    of every recognised token. ``«Иммануил Кант» → {«иммануил кант»,
    «immanuel kant»}`` because the gate also has to match an English
    Wikipedia article from a Russian-language session."""
    base = _normalise(entity)
    if not base:
        return set()
    variants: set[str] = {base}
    # Apply every cyr→lat replacement simultaneously, then every
    # lat→cyr replacement simultaneously. Two passes catch the
    # bidirectional case without combinatorial explosion.
    cyr_to_lat = base
    for cyr, lat in _TRANSLIT_PAIRS:
        cyr_to_lat = cyr_to_lat.replace(cyr, lat)
    if cyr_to_lat != base:
        variants.add(_normalise(cyr_to_lat))
    lat_to_cyr = base
    for cyr, lat in _TRANSLIT_PAIRS:
        lat_to_cyr = lat_to_cyr.replace(lat, cyr)
    if lat_to_cyr != base:
        variants.add(_normalise(lat_to_cyr))
    return {v for v in variants if v}


# Generic country / language-region words. The orchestrator often
# emits these alongside the topic head ("Россия", "Russia" for a
# /research about Russian VPN policy, "США", "USA" for a US-policy
# query, etc.). On their own they match a huge fraction of academic
# papers in any topic ("Развитие сельского хозяйства в России"
# survives a "Россия"-only match even though the query was about
# VPN). User report 2026-04-28: nuclear-medicine and agricultural-
# machinery DOIs survived the gate this way.
#
# Fix: a result must match at least one STRONG (= non-weak) entity
# to pass. Weak-only matches are ignored. If the orchestrator's
# entity list contains ONLY weak terms, we degrade gracefully and
# don't gate at all (rather than dropping every source).
_WEAK_ENTITY_TOKENS: frozenset[str] = frozenset({
    "россия", "россии", "россию", "россией",
    "russia", "russian", "russian federation", "rf",
    "российская федерация", "рф",
    "сша", "usa", "united states", "us",
    "europe", "европа", "евросоюз", "eu",
    "world", "мир", "global", "глобальный",
})


def _is_weak_entity(entity: str) -> bool:
    return _normalise(entity) in _WEAK_ENTITY_TOKENS


def passes_entity_gate(
    result: SearchResult, entities: list[str]
) -> bool:
    """True when at least one STRONG entity variant appears in the
    ``title + snippet + url`` haystack. Weak entities (country
    names like «Россия» / «USA») contribute a permissive signal
    only — they cannot single-handedly open the gate. See
    ``_WEAK_ENTITY_TOKENS`` for rationale."""
    if not entities:
        return True  # no entities → don't filter
    strong = [e for e in entities if not _is_weak_entity(e)]
    if not strong:
        # Orchestrator emitted only generic country names — degrade
        # gracefully by accepting any entity-list match rather than
        # blocking everything.
        strong = entities
    hay = _normalise(f"{result.title} {result.snippet} {result.url}")
    for ent in strong:
        for v in _entity_variants(ent):
            if v and v in hay:
                return True
    return False


def apply_entity_gate(
    results: list[SearchResult], *, entities: list[str]
) -> list[SearchResult]:
    if not entities:
        return results
    out = [r for r in results if passes_entity_gate(r, entities)]
    if len(out) != len(results):
        log.info(
            "research.filter.entity_gate",
            input=len(results),
            output=len(out),
            dropped=len(results) - len(out),
            entities=entities[:8],
        )
    return out


# ── rerank (cheap, no embeddings) ────────────────────────────────────────────

# Hosts that should be promoted for academic / research queries. Match
# is by suffix (covers regional Wikipedia subdomains, etc.).
_ACADEMIC_HOSTS: tuple[str, ...] = (
    "wikipedia.org", "wiktionary.org", "wikisource.org", "wikimedia.org",
    "plato.stanford.edu",
    "britannica.com",
    "jstor.org",
    "openalex.org", "doi.org", "crossref.org", "semanticscholar.org",
    "archive.org", "scholar.archive.org",
    "books.google.com", "scholar.google.com",
    "arxiv.org", "biorxiv.org", "medrxiv.org",
    "ncbi.nlm.nih.gov", "pubmed.ncbi.nlm.nih.gov",
    "springer.com", "link.springer.com",
    "cambridge.org", "oxford.ac.uk", "ox.ac.uk",
    "nature.com", "science.org", "cell.com",
    "tandfonline.com", "wiley.com", "sciencedirect.com",
    "ieee.org", "acm.org",
    "loc.gov", "bl.uk", "rsl.ru",
    "academia.edu", "researchgate.net",
)


def _is_academic_host(host: str) -> bool:
    if not host:
        return False
    for h in _ACADEMIC_HOSTS:
        if host == h or host.endswith("." + h):
            return True
    return False


def relevance_score(result: SearchResult, *, entities: list[str]) -> float:
    """Score that drives ``rerank``. Higher = more relevant."""
    title_norm = _normalise(result.title)
    snippet_norm = _normalise(result.snippet)
    url_norm = _normalise(result.url)
    host = _registered_host(result.url)

    s = 0.0
    if _is_academic_host(host):
        s += 5.0

    # Entity hits — title is more valuable than snippet, snippet more
    # than URL.
    for ent in entities:
        for v in _entity_variants(ent):
            if not v:
                continue
            if v in title_norm:
                s += 5.0
            elif v in snippet_norm:
                s += 2.0
            elif v in url_norm:
                s += 1.0

    # Demote shallow how-to / signup pages even when they slipped past
    # the blacklist.
    title_lc = title_norm.lower()
    if title_lc.startswith(("how to ", "what is ", "sign in", "download")):
        s -= 3.0

    # Engine-quality nudge: direct academic providers are worth a
    # touch more than the SearXNG chain.
    if result.engine in ("wikipedia", "openalex", "crossref"):
        s += 1.0

    return s


def rerank(
    results: list[SearchResult],
    *,
    entities: list[str],
    max_results: int | None = None,
) -> list[SearchResult]:
    """Return *results* sorted by ``relevance_score`` descending."""
    scored = [(relevance_score(r, entities=entities), r) for r in results]
    scored.sort(key=lambda t: t[0], reverse=True)
    out = [r for _, r in scored]
    if max_results is not None:
        out = out[:max_results]
    return out


__all__ = [
    "apply_blacklist",
    "apply_entity_gate",
    "is_blacklisted",
    "passes_entity_gate",
    "relevance_score",
    "rerank",
]
