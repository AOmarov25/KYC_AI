"""Source-locked report synthesis — research-deep-overhaul Phase C.

Replaces the legacy ``synthesise_report`` when ``research_cards_enabled``
is True. Two key differences:

1. The model receives a **CARDS list** as its evidence, not raw fetched
   content. Every card is one ``ClaimCard`` with ``claim``, ``quote``,
   ``confidence`` and ``source_url``. The synth prompt locks every
   factual statement to a card.
2. After the streamed Markdown is assembled, a **citation post-validator**
   strips any ``[anchor](https://…)`` whose URL is NOT in the union of
   ``card.source_url`` for the cards we passed in. The legacy path had
   no such guard — the model could (and did) invent URLs.

Failure modes:
* If ``materials`` has no claim-cards (Phase C pre-pass extracted
  nothing), the function falls through to the legacy
  ``synthesise_report`` so the user still gets *some* output. We log
  ``research.synthesise_v2.no_cards`` so an operator can see the soak
  is degenerating.
* If the LLM call streams an empty body, we likewise fall through.

This module is import-safe; the orchestrator chooses between v1/v2 at
call time based on the flag.
"""

from __future__ import annotations

import re
from typing import Any

import structlog

from kycai.llm.lite_client import handle_streaming
from kycai.research import models as M
from kycai.research.cards import ClaimCard

log = structlog.get_logger(__name__)


_SYSTEM_PROMPT_TEMPLATE = (
    "You are writing a deep-research Markdown report. Think ChatGPT "
    "Deep Research / Perplexity Pro — multi-page, evidence-rich, "
    "scholarly tone.\n"
    "\n"
    "LANGUAGE — HARD RULE: write the entire report in the user's "
    "language (Russian if they wrote in Cyrillic, English otherwise). "
    "Do NOT switch languages mid-sentence. Translate Latin/English "
    "terms when writing in Russian.\n"
    "\n"
    "EVIDENCE BINDING — HARD RULE: you are given a CLAIM CARDS list "
    "where each card carries a label `[c1]`, `[c2]`, … and contains "
    "the URL, the claim, an optional verbatim quote, a confidence "
    "level, optional contradictions, and entities. Every factual or "
    "interpretive statement in the report MUST be tied to at least "
    "one card via the `[cN]` token. When two cards disagree, "
    "present BOTH views and cite BOTH (`[c3][c5]`). When a card has "
    "low confidence, soften the claim («по ряду биографий…», «по "
    "оценкам ряда исследователей…»).\n"
    "\n"
    "CITATION FORMAT — HARD RULE:\n"
    "  * Use ONLY `[cN]` tokens (where N matches the card number "
    "below). Examples: «Кант поступил в университет в 1740 году "
    "[c3].», «Лекции охватывали логику и метафизику [c2][c5].»\n"
    "  * Do NOT write `[domain.com](url)` markdown links. Do NOT "
    "write bare URLs in body text. Only `[cN]` tokens.\n"
    "  * Multiple sources for one claim: chain the tokens "
    "`[c2][c5][c7]` — no commas, no spaces between brackets.\n"
    "  * Краткий ответ may omit citations (it summarises cited "
    "content from the body). Every other section requires "
    "citations on every factual sentence.\n"
    "  * DO NOT include a `## Источники` section yourself — the "
    "renumbering post-processor renders it automatically from the "
    "cards you cited.\n"
    "\n"
    "PROHIBITED:\n"
    "  * Specific dates, names, titles, page numbers, or "
    "quotations not directly supported by a `[cN]` card. If you "
    "don't have a card for it, DO NOT write it. There is no "
    "credit for «sounds plausible».\n"
    "  * Filler narrative — literary metaphors («архитектор "
    "современного университета», «философская лаборатория», "
    "«фундамент мировой мысли»), purple prose, rhetorical "
    "questions, motivational closing flourishes. Concrete dates, "
    "names, and quoted evidence are the WHOLE product. No filler.\n"
    "  * Repeating yourself across sections. If the cards don't "
    "support more depth, don't fake depth — write «недостаточно "
    "данных в собранных источниках для этого среза» and move on.\n"
    "\n"
    "TARGET LENGTH — HARD BUDGET: the user explicitly asked for "
    "~{target_pages} pages of body text, which equals "
    "{target_words_min}-{target_words_max} words EXCLUDING the "
    "title, headers and the auto-generated Источники section. "
    "This is a HARD MINIMUM, not a soft suggestion — falling short "
    "is the #1 failure mode of this task. Concrete budget per "
    "section: with {section_count} thematic sections, aim for "
    "~{section_words} words EACH. Track yourself as you write — "
    "if a section is under {section_words_floor} words and the "
    "cards still have material, EXPAND it (cite more cards, "
    "compare claims, quote evidence). The cards almost always "
    "support {target_words_max}+ words of substance — under-"
    "shooting means you're summarising too tightly, not that you "
    "ran out. Only state «недостаточно данных» for a specific "
    "section if you genuinely have <2 cards mapped to that "
    "section's theme. Do NOT pad with filler narrative — instead "
    "add depth: more direct quotes, more cross-source comparison, "
    "more contextual detail from cards.\n"
    "\n"
    "{structure_block}"
)


def _collect_url_titles(
    materials: list[dict[str, Any]],
) -> dict[str, str]:
    """Build a normalised url → page-title map from the orchestrator's
    per-step ``materials``. Each step yields a ``fetched`` list of
    ``{url, title, content}`` dicts; we just want the URL→title side
    of that for ГОСТ bibliography rendering."""
    out: dict[str, str] = {}
    for m in materials:
        for f in m.get("fetched", []) or []:
            if not isinstance(f, dict):
                continue
            url = (f.get("url") or "").strip()
            title = (f.get("title") or "").strip()
            if not url:
                continue
            key = url.lower().rstrip("/")
            if title and key not in out:
                out[key] = title
    return out


_GOST_STRUCTURE = (
    "STRUCTURE (Markdown) — ГОСТ 7.32-2017 layout. EVERY heading "
    "MUST contain a concrete topic-specific title in the user's "
    "language — NEVER a placeholder like «А», «Б», «<название>», "
    "«<Тема>», «Раздел 1», «Section A», «Untitled». Replace every "
    "`<…>` slot below with concrete words derived from the "
    "research question and the cards.\n"
    "\n"
    "  # «Заголовок работы — точная тема в кавычках, например "
    "Анализ тенденций использования VPN в России в 2022-2026 гг.»\n"
    "\n"
    "  ## РЕФЕРАТ\n"
    "  3-5 предложений: объект исследования, цель, методы, "
    "результаты, ключевые слова (4-8 терминов через запятую, "
    "ПРОПИСНЫМИ). Без цитат.\n"
    "\n"
    "  ## СОДЕРЖАНИЕ\n"
    "  Перечисление ВСЕХ нумерованных разделов основной части "
    "(см. ниже) с их РЕАЛЬНЫМИ заголовками — теми же словами, "
    "что и в самих заголовках разделов. Без страниц — рендерер "
    "проставит автоматически. ЗАПРЕЩЕНО писать в этом разделе "
    "буквы-плейсхолдеры (А, Б, В, Г) или фразы типа «Раздел 1». "
    "Если не знаешь концретного названия — придумай тематичное "
    "из карточек.\n"
    "\n"
    "  ## ВВЕДЕНИЕ\n"
    "  Актуальность темы, цель работы, задачи (списком, 3-6 "
    "штук), объект и предмет, методы, краткая характеристика "
    "собранных источников [cN]. 400-800 слов.\n"
    "\n"
    "  ## 1 <конкретный заголовок раздела о ПЕРВОМ тематическом "
    "блоке — например «Правовое регулирование VPN-сервисов в "
    "Российской Федерации»>\n"
    "  ### 1.1 <конкретный заголовок подраздела — НЕ «А», НЕ "
    "«Подраздел 1», а тематично>\n"
    "  ### 1.2 <конкретный заголовок>\n"
    "  ## 2 <конкретный заголовок второго раздела — НЕ «Б»>\n"
    "  ## 3 <конкретный заголовок третьего раздела — НЕ «В»>\n"
    "  …\n"
    "  Всего {section_count}±2 разделов верхнего уровня, "
    "арабскими цифрами. В каждом минимум 2 подраздела (### 1.1, "
    "### 1.2 …). Каждый раздел: 600-1500 слов. Цитата [cN] на "
    "каждом фактическом утверждении. Точка после заголовка НЕ "
    "ставится. Заголовок должен ясно отвечать на вопрос «о чём "
    "этот раздел?» с привязкой к теме исследования.\n"
    "\n"
    "  ## ЗАКЛЮЧЕНИЕ\n"
    "  Краткие итоги по каждой задаче из введения, конкретные "
    "выводы, направления дальнейших исследований. Без новых "
    "цитат. 300-600 слов.\n"
    "\n"
    "  ВАЖНО: НЕ пиши раздел «Список использованных источников» "
    "сам — рендерер вставит его автоматически по ГОСТ Р "
    "7.0.100-2018 / 7.82-2001.\n"
)


_DEFAULT_STRUCTURE = (
    "STRUCTURE (Markdown):\n"
    "  # <descriptive title — not generic, no «Полный отчёт»>\n\n"
    "  ## Краткий ответ\n"
    "  3-6 sentence executive summary, no citations needed.\n\n"
    "  ## Введение\n"
    "  1-3 paragraphs framing the topic and what evidence covers. "
    "Cite [cN] at first non-trivial factual mention.\n\n"
    "  ## <thematic section 1> ... ## <thematic section N>\n"
    "  6-12 thematic sections (NOT one-per-card; re-organise by "
    "theme/period/argument). Each: 400-1500 words. Use ### sub-"
    "headings. Cite [cN] on every factual sentence. If a section "
    "has no cards, write «недостаточно данных в собранных "
    "источниках» and move on (don't fabricate).\n\n"
    "  ## Открытые вопросы и ограничения\n"
    "  Where the evidence runs out: which cards conflict, what's "
    "absent from the cards, what further sources would resolve.\n"
)


def _render_title_page(meta: dict) -> str:
    """Render a ГОСТ 7.32-2017 title-page block from the user-
    supplied ``formatting_meta``. Missing fields render as blanks
    (``__________``) so the user can fill them in by hand if they
    skipped the question — this matches typical ГОСТ practice for
    drafts.

    The block goes ABOVE the report ``#`` heading so the docx
    renderer treats it as a separate first page."""
    def _f(key: str) -> str:
        v = meta.get(key)
        return v.strip() if isinstance(v, str) and v.strip() else "__________"

    work_type = _f("work_type")
    institution = _f("institution")
    department = _f("department")
    author = _f("author")
    supervisor = _f("supervisor")
    city = _f("city")
    year = _f("year")
    topic = _f("topic_full")
    udk = meta.get("udk")
    udk_line = f"УДК {udk.strip()}\n\n" if isinstance(udk, str) and udk.strip() else ""

    lines = [
        "<!-- ГОСТ 7.32-2017 титульный лист -->",
        "",
        institution.upper() if institution != "__________" else institution,
        department,
        "",
        udk_line.rstrip(),
        "",
        f"**{work_type.upper()}**",
        "",
        "на тему:",
        f"**«{topic}»**",
        "",
        f"Выполнил(а): {author}",
        f"Научный руководитель: {supervisor}",
        "",
        f"{city} — {year}",
        "",
        "---",
        "",
    ]
    return "\n".join(line for line in lines if line is not None)


def _build_system_prompt(
    target_pages: int,
    n_cards: int,
    *,
    gost: bool = False,
) -> str:
    # 350 wpm is the assumed conversion. Use a min/max band so the
    # model sees a clear floor (not just an aspirational target).
    target_words_max = target_pages * 380
    target_words_min = int(target_pages * 320)
    # Section count: more sections for larger reports, capped at 12.
    # Aim for ~3 pages per thematic section as a default.
    section_count = max(6, min(12, target_pages // 2))
    section_words = max(300, target_words_max // max(section_count, 1))
    section_words_floor = int(section_words * 0.7)
    # ГОСТ 7.32-2017 / 7.0.100-2018 / 7.82-2001 / 7.1-2003 layout
    # OR free-form deep-research layout. The structure block is
    # the only place the rules diverge — citation, language, and
    # length rules above are identical for both modes.
    if gost:
        gost_directive = (
            "\n"
            "ГОСТ — HARD RULE: this report must satisfy ГОСТ 7.32-2017 "
            "(структура), ГОСТ Р 7.0.100-2018 (библиография), ГОСТ "
            "7.82-2001 (электронные ресурсы), ГОСТ 7.1-2003 "
            "(совместимая старая форма). Do not deviate from the "
            "ГОСТ structure below. Заголовки разделов ВЕРХНЕГО "
            "уровня — ПРОПИСНЫМИ буквами, без точки в конце. "
            "Подразделы (### N.M) — обычным регистром, без точки. "
            "Не используй emoji, маркированные списки только для "
            "перечислений в задачах введения и выводах. Каждое "
            "фактическое утверждение — со ссылкой [cN].\n"
        )
        structure_block = gost_directive + _GOST_STRUCTURE.format(
            section_count=section_count,
        )
    else:
        structure_block = _DEFAULT_STRUCTURE
    return _SYSTEM_PROMPT_TEMPLATE.format(
        target_pages=target_pages,
        target_words_min=target_words_min,
        target_words_max=target_words_max,
        section_count=section_count,
        section_words=section_words,
        section_words_floor=section_words_floor,
        structure_block=structure_block,
    )


def _format_cards_for_prompt(cards: list[ClaimCard]) -> str:
    """Render the cards list into a prompt block. Each card gets a
    `[cN]` label so the model can cite it directly via the same
    token in its output. Quotes are shown so the model can reuse
    them verbatim; URLs are kept compact (the renumber post-pass
    rebuilds the canonical Источники section)."""
    if not cards:
        return "(no cards)"
    lines: list[str] = []
    for i, c in enumerate(cards, start=1):
        line = (
            f"[c{i}] confidence={c.confidence} kind={c.kind}\n"
            f"    url: {c.source_url}\n"
            f"    claim: {c.claim}"
        )
        if c.quote:
            line += f"\n    quote: «{c.quote}»"
        if c.contradicts:
            line += f"\n    contradicts: {'; '.join(c.contradicts[:3])}"
        if c.entities:
            line += f"\n    entities: {', '.join(c.entities[:6])}"
        lines.append(line)
    return "\n\n".join(lines)


# ── citation post-validator ──────────────────────────────────────────────────


# Old-style markdown link regex — kept for backwards-compat shim.
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
# New numbered-citation regex: `[c12]`, `[c3]`, etc. The model is
# told to chain (`[c3][c5]`) so each token is independent.
_CARD_REF_RE = re.compile(r"\[c(\d+)\]")
# Existing-Источники strip — captures any model-emitted bibliography
# section so the post-processor can replace it with the canonical one.
_SOURCES_HEADER_RE = re.compile(
    r"\n#+\s*("
    r"Источники"
    r"|Список\s+(?:использованных\s+)?источников"
    r"|Список\s+литературы"
    r"|Sources"
    r"|References"
    r"|Bibliography"
    r"|Литература"
    r")\b.*?$",
    re.IGNORECASE | re.DOTALL,
)


def _norm_url(url: str) -> str:
    return (url or "").strip().lower().rstrip("/")


def _gost_source_entry(
    new_idx: int,
    card: ClaimCard,
    title: str | None,
    today_iso: str,
) -> str:
    """ГОСТ Р 7.0.100-2018 + ГОСТ 7.82-2001 entry for an electronic
    resource. We don't have full bibliographic metadata (no author,
    no publisher) — so we render the «электронный текстовый ресурс
    удалённого доступа» short form mandated by 7.82-2001:

    ``N. Название ресурса. — Текст : электронный // URL : <url>
    (дата обращения: ДД.ММ.ГГГГ).``

    Falls back to the card's claim (truncated) when the page title
    is missing. Section/page markers (``page_or_section``) are
    appended where present, satisfying the «сведения о
    местоположении» part of 7.0.100-2018 §5.4."""
    name = (title or "").strip() or (card.claim or "").strip()
    if len(name) > 220:
        name = name[:217] + "…"
    name = name.rstrip(".")
    locator = ""
    if card.page_or_section:
        loc = card.page_or_section.strip()
        if loc:
            locator = f". — {loc[:120]}"
    return (
        f"{new_idx}. {name}{locator}. — Текст : электронный // "
        f"URL : {card.source_url} (дата обращения: {today_iso})."
    )


def renumber_citations_and_build_sources(
    report_md: str,
    cards: list[ClaimCard],
    *,
    url_to_title: dict[str, str] | None = None,
    gost: bool = False,
    today_iso: str | None = None,
) -> tuple[str, int, list[str]]:
    """Phase-4 (P1) post-processor. Walk *report_md* for `[cN]`
    citation tokens; each N must be a 1-based index into *cards*.

    Steps:
      1. Strip any model-emitted bibliography section — we'll
         rebuild the canonical version below.
      2. Scan body for `[cN]`. Build a map ``orig_idx → new_idx``
         in order of first appearance, drop out-of-range tokens.
      3. Replace every `[cN]` with `[K]` (K = new sequential
         number). Out-of-range or non-numeric cN tokens get
         removed entirely.
      4. Append a fresh bibliography section listing only the
         cards actually cited, numbered 1..K. When *gost* is
         True the section header is «Список использованных
         источников» and entries follow ГОСТ Р 7.0.100-2018 / ГОСТ
         7.82-2001 short form for electronic resources; otherwise a
         plain ``## Источники`` block with ``N. URL — annotation``.

    *url_to_title* maps each card's URL to its source page title
    (collected by the orchestrator at fetch time). Used by ГОСТ
    rendering to populate the «Название» field; ignored in plain
    mode.

    Returns ``(clean_report, n_cited, dropped_tokens)``.
    """
    n = len(cards)

    # Strip any pre-existing bibliography section
    body = _SOURCES_HEADER_RE.sub("", report_md).rstrip()

    # Strip leftover stray markdown URL citations (defensive — model
    # may forget the rule). We turn `[anchor](url)` into just
    # `anchor` when the URL doesn't match a card; when it does match,
    # we look up the card index and turn it into [cN] so the next
    # pass picks it up. Cheap; defends against partial compliance.
    norm_to_idx = {_norm_url(c.source_url): i + 1 for i, c in enumerate(cards)}

    def _md_link_sub(m: re.Match[str]) -> str:
        anchor, url = m.group(1), m.group(2)
        idx = norm_to_idx.get(_norm_url(url))
        if idx is not None:
            return f"{anchor} [c{idx}]"
        return anchor  # disallowed url → drop link, keep anchor text

    body = _MD_LINK_RE.sub(_md_link_sub, body)

    # URL-level dedupe: multiple cards can share a source_url
    # (extractor produces N claims per page, AND two plan steps may
    # have fetched the same page). Without this dedupe, the same
    # URL appeared twice / thrice in the bibliography and the body
    # cited each duplicate independently. Track new_idx by URL and
    # remember which card "won" the slot for rendering.
    seen_urls: list[str] = []
    url_to_new_idx: dict[str, int] = {}
    url_to_first_card_idx: dict[str, int] = {}
    dropped: list[str] = []

    def _ref_sub(m: re.Match[str]) -> str:
        try:
            orig = int(m.group(1))
        except ValueError:
            dropped.append(m.group(0))
            return ""
        if orig < 1 or orig > n:
            dropped.append(m.group(0))
            return ""
        url = _norm_url(cards[orig - 1].source_url)
        if not url:
            dropped.append(m.group(0))
            return ""
        if url not in url_to_new_idx:
            seen_urls.append(url)
            url_to_new_idx[url] = len(seen_urls)
            url_to_first_card_idx[url] = orig
        return f"[{url_to_new_idx[url]}]"

    body = _CARD_REF_RE.sub(_ref_sub, body)

    if not seen_urls:
        return body.rstrip() + "\n", 0, dropped

    if gost:
        from datetime import datetime, timezone
        today = today_iso or datetime.now(timezone.utc).strftime("%d.%m.%Y")
        title_map = url_to_title or {}
        src_lines: list[str] = ["", "## Список использованных источников", ""]
        for new_idx, url in enumerate(seen_urls, start=1):
            orig_idx = url_to_first_card_idx[url]
            c = cards[orig_idx - 1]
            page_title = title_map.get(url) \
                or title_map.get((c.source_url or "").strip())
            src_lines.append(_gost_source_entry(new_idx, c, page_title, today))
    else:
        src_lines = ["", "## Источники", ""]
        for new_idx, url in enumerate(seen_urls, start=1):
            orig_idx = url_to_first_card_idx[url]
            c = cards[orig_idx - 1]
            annotation = c.claim
            if len(annotation) > 160:
                annotation = annotation[:157] + "…"
            # Plain numbered list — `1. url — annotation` per line.
            # Markdown's ordered-list syntax renders cleanly in .docx
            # and Telegram and avoids the prior `[N] …` form which the
            # docx renderer treated as an inline citation token.
            src_lines.append(f"{new_idx}. {c.source_url} — {annotation}")
    src_block = "\n".join(src_lines)

    return body.rstrip() + "\n\n" + src_block + "\n", len(seen_urls), dropped


def strip_unbacked_citations(
    report_md: str, *, allowed_urls: set[str]
) -> tuple[str, list[str]]:
    """Legacy v1 post-validator — kept for tests / external callers.
    The new pipeline uses :func:`renumber_citations_and_build_sources`
    instead. This still strips disallowed `[anchor](url)` markdown
    links, leaving the anchor text behind."""
    norm_allowed = {_norm_url(u) for u in allowed_urls}
    dropped: list[str] = []

    def _sub(match: re.Match[str]) -> str:
        anchor, url = match.group(1), match.group(2)
        if _norm_url(url) in norm_allowed:
            return match.group(0)
        dropped.append(url)
        return anchor

    cleaned = _MD_LINK_RE.sub(_sub, report_md)
    return cleaned, dropped


# ── public entry point ──────────────────────────────────────────────────────


def collect_cards_from_materials(
    materials: list[dict[str, Any]],
) -> list[ClaimCard]:
    """Pull all ClaimCard objects out of ``session.plan`` materials.

    The orchestrator stores each step's findings as a dict with a
    ``cards`` field (Phase C). Older format had ``summary`` only — we
    skip those when in v2 mode (the legacy path takes them)."""
    out: list[ClaimCard] = []
    for m in materials:
        for raw in m.get("cards", []) or []:
            if isinstance(raw, ClaimCard):
                out.append(raw)
                continue
            if isinstance(raw, dict):
                try:
                    out.append(ClaimCard.model_validate(raw))
                except Exception:  # noqa: BLE001
                    continue
    return out


async def synthesise_report_v2(
    *,
    session: M.ResearchSessionState,
    materials: list[dict[str, Any]],
    user_id: str,
    api_key: str | None,
) -> tuple[str, list[str]]:
    """Generate the deep-research report from claim cards.

    Returns ``(markdown, dropped_citation_urls)``. The orchestrator
    can log the dropped count and fall back if it's pathological."""
    cards = collect_cards_from_materials(materials)
    log.info(
        "research.synthesise_v2.start",
        user_id=user_id,
        cards=len(cards),
        steps=len(session.plan),
    )
    if not cards:
        log.warning(
            "research.synthesise_v2.no_cards",
            user_id=user_id, steps=len(session.plan),
        )
        return "", []

    plan_str = "\n".join(
        f"  - {s.title}: {s.description}" for s in session.plan
    )
    cards_block = _format_cards_for_prompt(cards)
    target_pages = session.target_pages or 15
    target_words_min = int(target_pages * 320)
    target_words_max = target_pages * 380
    formatting_meta = session.formatting_meta or None
    gost = bool(formatting_meta)
    gost_user_hint = ""
    if gost and formatting_meta:
        topic = (formatting_meta.get("topic_full") or "").strip()
        work_type = (formatting_meta.get("work_type") or "").strip()
        gost_user_hint = (
            "\n\nГОСТ-OFORMLENIE — REQUIRED. The report must use "
            "the ГОСТ 7.32-2017 structure described in your system "
            "prompt. "
            + (f"Тип работы: {work_type}. " if work_type else "")
            + (f"Тема: «{topic}». " if topic else "")
            + "Не пиши титульный лист и список источников — рендерер "
            "проставит их автоматически из метаданных и карточек."
        )
    user_payload = (
        f"Research question:\n{session.question}\n\n"
        f"Plan (structure reference; reorganise thematically):\n{plan_str}\n\n"
        f"TARGET: ~{target_pages} pages of body text. HARD MINIMUM: "
        f"{target_words_min} words; aim for ~{target_words_max} "
        f"words. Failing to reach the minimum is the #1 failure of "
        f"this task — extract more depth from the cards rather than "
        f"summarising too tightly.{gost_user_hint}\n\n"
        f"CLAIM CARDS ({len(cards)} total) — your only allowed "
        f"evidence. Cite by [cN] matching the labels:\n\n{cards_block}\n"
    )

    system_prompt = _build_system_prompt(
        target_pages, len(cards), gost=gost,
    )
    parts: list[str] = []
    async for chunk in handle_streaming(
        user_payload,
        "research_synthesis",
        history=[{"role": "system", "content": system_prompt}],
        api_key=api_key,
        user_id=user_id,
    ):
        parts.append(chunk)
    raw_md = "".join(parts).strip()

    if not raw_md:
        return "", []

    # Length-rescue pass — if the model under-shot the floor (it
    # often does on the first try despite the prompt), CONTINUE the
    # draft with additional thematic sections rather than asking the
    # model to «rewrite the whole thing extended» (which it copies
    # back unchanged). Word count is whitespace-split, ignoring the
    # auto-generated «## Источники» section if the model emitted one.
    body_for_count = _SOURCES_HEADER_RE.sub("", raw_md).rstrip()
    word_count = len(body_for_count.split())
    extend_passes = 0
    while (
        word_count < target_words_min
        and extend_passes < 3
        and len(cards) >= 3
    ):
        extend_passes += 1
        deficit = target_words_min - word_count
        log.info(
            "research.synthesise_v2.extend",
            user_id=user_id,
            pass_n=extend_passes,
            target_min=target_words_min,
            current_words=word_count,
            deficit=deficit,
        )
        # Strip any model-emitted sources block before continuation
        # so we don't end up with stale Источники mid-document; the
        # final renumber pass rebuilds it once at the end.
        body_for_count = _SOURCES_HEADER_RE.sub("", raw_md).rstrip()
        # Show the model only the EXISTING HEADING LIST (not the
        # full draft tail) so it can't drift into rewriting. Earlier
        # we showed the last 3000 chars of the draft; that caused
        # the model to start its «extension» with a fresh ВВЕДЕНИЕ +
        # СОДЕРЖАНИЕ block, duplicating the report. Showing only
        # headings is enough context to avoid title clashes.
        existing_headings = re.findall(
            r"^#{2,3}\s+(.+)$", body_for_count, flags=re.MULTILINE,
        )
        existing_block = (
            "\n".join(f"  - {h}" for h in existing_headings) or "  (none)"
        )
        cards_block = _format_cards_for_prompt(cards)
        extend_prompt = (
            f"You are EXTENDING a research report you already "
            f"wrote. The existing draft has {word_count} words but "
            f"the user requires at least {target_words_min} "
            f"(~{target_pages} pages); you owe ≥{deficit} more "
            f"words.\n\n"
            f"EXISTING HEADINGS (in order — DO NOT repeat any of "
            f"these, do NOT rewrite the report, do NOT emit a new "
            f"title / РЕФЕРАТ / СОДЕРЖАНИЕ / ВВЕДЕНИЕ / "
            f"ЗАКЛЮЧЕНИЕ):\n{existing_block}\n\n"
            f"YOUR TASK: write 1-3 BRAND-NEW thematic sections "
            f"that fit between the last existing thematic section "
            f"and ЗАКЛЮЧЕНИЕ, drawing on cards you haven't fully "
            f"exploited yet. Each new section: 600-1500 words, "
            f"with a concrete topic-specific `## <heading>` (or "
            f"`## N <heading>` if the report uses ГОСТ numbering — "
            f"continue the existing numbering sequence). Cite "
            f"[cN] on every factual sentence.\n\n"
            f"HARD RULES (violation = retry):\n"
            f"  * Output ONLY the new sections. Start your reply "
            f"DIRECTLY with `## ` — no prose before, no «Вот "
            f"продолжение», no «Примечание».\n"
            f"  * Do NOT include any heading from the existing "
            f"list above. Do NOT include `## Источники` / `## "
            f"Список использованных источников`.\n"
            f"  * Each new heading must be a CONCRETE topic phrase "
            f"in the report's language — never «Раздел N», «А», "
            f"«Б», «<placeholder>».\n"
            f"  * Same language as the existing draft.\n"
            f"  * No filler narrative; every sentence carries a "
            f"[cN] card-backed fact.\n\n"
            f"CLAIM CARDS (cite by [cN]):\n\n{cards_block}\n"
        )
        parts2: list[str] = []
        async for chunk in handle_streaming(
            extend_prompt,
            "research_synthesis",
            history=[{"role": "system", "content": system_prompt}],
            api_key=api_key,
            user_id=user_id,
        ):
            parts2.append(chunk)
        extension = "".join(parts2).strip()
        if not extension:
            break
        # Defensive: if the model included a sources section, a
        # title page, or a РЕФЕРАТ/СОДЕРЖАНИЕ/ВВЕДЕНИЕ/ЗАКЛЮЧЕНИЕ
        # block despite the rule, strip them so we don't end up
        # with two of each.
        extension = _SOURCES_HEADER_RE.sub("", extension).rstrip()
        extension = re.sub(
            r"(?im)^\s*#{1,3}\s*(РЕФЕРАТ|СОДЕРЖАНИЕ|ВВЕДЕНИЕ|"
            r"ЗАКЛЮЧЕНИЕ|Заключение|Введение|Реферат|Содержание)"
            r"\b.*?(?=^\s*#|\Z)",
            "",
            extension,
            flags=re.DOTALL,
        ).rstrip()
        # Strip any leading «Примечание» / «Вот продолжение» line
        # before the first `##` heading.
        m_first_h = re.search(r"^#{2,3}\s", extension, flags=re.MULTILINE)
        if m_first_h:
            extension = extension[m_first_h.start():]
        added_words = len(extension.split())
        if added_words < 50:
            # Trivial output — model gave up. Accept what we have.
            break
        raw_md = body_for_count + "\n\n" + extension
        body_for_count = raw_md
        word_count = len(body_for_count.split())

    url_to_title = _collect_url_titles(materials) if gost else None
    cleaned, n_cited, dropped = renumber_citations_and_build_sources(
        raw_md, cards, url_to_title=url_to_title, gost=gost,
    )
    if gost and formatting_meta:
        cleaned = _render_title_page(formatting_meta) + "\n" + cleaned
    log.info(
        "research.synthesise_v2.done",
        user_id=user_id,
        target_pages=target_pages,
        target_words_min=target_words_min,
        body_words=word_count,
        extend_passes=extend_passes,
        chars=len(cleaned),
        n_cited=n_cited,
        dropped_tokens=len(dropped),
        gost=gost,
    )
    return cleaned, dropped


__all__ = [
    "collect_cards_from_materials",
    "renumber_citations_and_build_sources",
    "strip_unbacked_citations",
    "synthesise_report_v2",
]
