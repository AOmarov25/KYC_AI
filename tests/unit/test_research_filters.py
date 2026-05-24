"""Unit tests for kycai.research.filters — the Phase B blacklist /
entity-gate / rerank pipeline."""

from __future__ import annotations

from kycai.research import filters as F
from kycai.tools.search import SearchResult


def _r(
    *,
    url: str,
    title: str = "",
    snippet: str = "",
    engine: str = "searxng:google",
) -> SearchResult:
    return SearchResult(title=title, url=url, snippet=snippet, engine=engine)


# ── blacklist ────────────────────────────────────────────────────────────────


def test_blacklist_drops_known_porn_host_exact() -> None:
    bad = _r(url="https://thothub.org/foo", title="x")
    assert F.is_blacklisted(bad) is True


def test_blacklist_drops_known_subdomain() -> None:
    bad = _r(url="https://news.thothub.tv/article", title="x")
    assert F.is_blacklisted(bad) is True


def test_blacklist_drops_gmail_help_seo() -> None:
    bad = _r(
        url="https://support.google.com/mail/answer/8494?hl=en",
        title="Sign in to Gmail",
    )
    assert F.is_blacklisted(bad) is True


def test_blacklist_drops_path_pattern_even_on_clean_host() -> None:
    bad = _r(url="https://example.com/porn/teen", title="x")
    assert F.is_blacklisted(bad) is True


def test_blacklist_keeps_legit_host() -> None:
    good = _r(url="https://en.wikipedia.org/wiki/Immanuel_Kant", title="t")
    assert F.is_blacklisted(good) is False


def test_apply_blacklist_filters_in_order_preserving_form() -> None:
    raw = [
        _r(url="https://wikipedia.org/wiki/Kant"),
        _r(url="https://thothub.org/x"),
        _r(url="https://plato.stanford.edu/entries/kant"),
        _r(url="https://elakiri.com/threads/foo"),
    ]
    out = F.apply_blacklist(raw)
    assert len(out) == 2
    assert all(
        "thothub" not in r.url and "elakiri" not in r.url for r in out
    )


# ── entity gate ──────────────────────────────────────────────────────────────


def test_entity_gate_lets_through_direct_match() -> None:
    r = _r(
        url="https://en.wikipedia.org/wiki/Immanuel_Kant",
        title="Immanuel Kant",
        snippet="German philosopher",
    )
    assert F.passes_entity_gate(r, ["Immanuel Kant"]) is True


def test_entity_gate_lets_through_cyrillic_match() -> None:
    r = _r(
        url="https://ru.wikipedia.org/wiki/Кант",
        title="Иммануил Кант",
        snippet="немецкий философ",
    )
    assert F.passes_entity_gate(r, ["Иммануил Кант"]) is True


def test_entity_gate_translit_cyrillic_to_latin() -> None:
    """Russian session entities must still match an English Wikipedia
    article — this is the whole reason translit exists."""
    r = _r(
        url="https://en.wikipedia.org/wiki/Immanuel_Kant",
        title="Immanuel Kant",
        snippet="lectured at the University of Königsberg",
    )
    assert F.passes_entity_gate(r, ["Иммануил Кант"]) is True
    assert F.passes_entity_gate(r, ["Кёнигсберг"]) is True


def test_entity_gate_translit_latin_to_cyrillic() -> None:
    r = _r(
        url="https://ru.wikipedia.org/wiki/Кант",
        title="Иммануил Кант",
        snippet="философ из Кёнигсберга",
    )
    assert F.passes_entity_gate(r, ["Kant"]) is True
    assert F.passes_entity_gate(r, ["Königsberg"]) is True


def test_entity_gate_drops_unrelated_result() -> None:
    r = _r(
        url="https://x.test/random",
        title="How to make pancakes",
        snippet="cooking recipe",
    )
    assert F.passes_entity_gate(r, ["Иммануил Кант"]) is False
    assert F.passes_entity_gate(r, ["Kant"]) is False


def test_entity_gate_empty_entities_passes_all() -> None:
    r = _r(url="https://x.test/whatever", title="anything", snippet="any")
    assert F.passes_entity_gate(r, []) is True


def test_apply_entity_gate_preserves_order() -> None:
    rs = [
        _r(url="https://x.test/a", title="Kant lectured"),
        _r(url="https://x.test/b", title="Pancakes"),
        _r(url="https://x.test/c", title="Königsberg history"),
    ]
    out = F.apply_entity_gate(rs, entities=["Kant", "Königsberg"])
    assert [r.url for r in out] == ["https://x.test/a", "https://x.test/c"]


# ── rerank / relevance score ─────────────────────────────────────────────────


def test_relevance_score_boosts_academic_host() -> None:
    high = _r(url="https://en.wikipedia.org/wiki/Immanuel_Kant", title="x")
    low = _r(url="https://blog.example.com/some-post", title="x")
    assert F.relevance_score(high, entities=[]) > F.relevance_score(
        low, entities=[]
    )


def test_relevance_score_title_hit_outweighs_url_hit() -> None:
    title_hit = _r(
        url="https://example.org/page",
        title="Immanuel Kant on metaphysics",
        snippet="",
    )
    url_only = _r(
        url="https://example.org/wiki/Kant_topic", title="An overview"
    )
    assert F.relevance_score(
        title_hit, entities=["Kant"]
    ) > F.relevance_score(url_only, entities=["Kant"])


def test_relevance_score_demotes_how_to() -> None:
    bad = _r(url="https://x.test/a", title="How to learn philosophy")
    good = _r(url="https://x.test/b", title="Kant's Critique of Pure Reason")
    assert F.relevance_score(good, entities=["Kant"]) > F.relevance_score(
        bad, entities=["Kant"]
    )


def test_rerank_promotes_wikipedia_to_top() -> None:
    raw = [
        _r(url="https://blog.example.com/kant-overview", title="Kant overview"),
        _r(url="https://en.wikipedia.org/wiki/Immanuel_Kant", title="Immanuel Kant"),
        _r(url="https://random.test/x", title="random"),
    ]
    out = F.rerank(raw, entities=["Kant"])
    assert "wikipedia.org" in out[0].url


def test_rerank_caps_max_results() -> None:
    raw = [_r(url=f"https://x.test/{i}", title=f"Kant {i}") for i in range(10)]
    out = F.rerank(raw, entities=["Kant"], max_results=3)
    assert len(out) == 3


def test_rerank_engine_nudge_for_direct_providers() -> None:
    """Direct providers (wikipedia engine label) get a small bonus —
    even when academic-host bonus is the same."""
    direct = _r(
        url="https://en.wikipedia.org/wiki/Kant",
        title="Kant",
        engine="wikipedia",
    )
    via_searxng = _r(
        url="https://en.wikipedia.org/wiki/Kant",
        title="Kant",
        engine="searxng:google",
    )
    assert F.relevance_score(direct, entities=["Kant"]) > F.relevance_score(
        via_searxng, entities=["Kant"]
    )


# ── weak-entity gate (2026-04-28) ────────────────────────────────────────────


def test_entity_gate_rejects_weak_only_match() -> None:
    """User report: nuclear-medicine and agricultural-machinery DOIs
    survived a /research about VPN policy because the entity list
    contained «Россия» and the off-topic title also mentioned
    «России». A weak country-name match alone must not open the
    gate when stronger topic entities are present in the list."""
    off_topic = _r(
        url="https://doi.org/10.17513/fr.42088",
        title="OVERVIEW OF RUSSIAN NUCLEAR MEDICINE MARKET",
        snippet="Анализ рынка ядерной медицины в России",
    )
    assert F.passes_entity_gate(
        off_topic, ["VPN", "Россия", "Russia", "Roskomnadzor"]
    ) is False


def test_entity_gate_accepts_strong_match() -> None:
    """The companion case — when the strong entity ALSO appears in
    the result, it passes regardless of how weakly «Россия» helps."""
    on_topic = _r(
        url="https://doi.org/10.18411/lj-12-2020-41",
        title="How VPN works and a review of the best VPN providers",
        snippet="Обзор технологии и провайдеров",
    )
    assert F.passes_entity_gate(
        on_topic, ["VPN", "Россия", "Russia"]
    ) is True


def test_entity_gate_falls_back_when_only_weak_entities() -> None:
    """If the orchestrator emitted ONLY weak entities (rare bug),
    we shouldn't drop every result — degrade gracefully and accept
    nominative «Россия» appears verbatim in the title here."""
    r = _r(
        url="https://example.test/x",
        title="Какая-то статья про Россия",
        snippet="общий текст",
    )
    assert F.passes_entity_gate(r, ["Россия", "Russia"]) is True
