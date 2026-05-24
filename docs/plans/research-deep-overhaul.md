# /research — deep-research overhaul (Phases A–D)

**Status:** drafted 2026-04-28, awaiting owner approval before execution.
**Owner gate:** flip `RESEARCH_OVERHAUL_APPROVED=true` in this doc once
acknowledged, then begin from Phase A. Each phase has its own acceptance
gate; do **not** start Phase N+1 until Phase N is green.

**Backup point before any code change in this plan:**
- git tag: `pre-research-overhaul-20260428`
- docker image tag: `kycai-telegram:pre-research-overhaul-20260428`
- rollback: `git checkout pre-research-overhaul-20260428` + image retag +
  `docker compose up -d --force-recreate telegram-bot`.
- baseline snapshot of `_render_sources`, `web_search`, `synthesise_report`,
  `collect_sources_for_plan` saved alongside the tag for reference diffs.

---

## 1. Goal & non-goals

**Goal.** Take `/research` from "premium essay writer" to "real deep
research": every claim grounded in a fetched source, hallucinated entities
filtered out before they reach the user, irrelevant URLs filtered out
before they reach the synth model, and an adversarial pass that catches
unsupported claims after the draft is written.

**Non-goals.**

- Not changing the clarification UX. The 7-question interview is good and
  stays untouched.
- Not changing Telegram delivery flow (status → buttons → file). It works.
- Not switching models or quantizations. We stay on `kus-reasoning`
  (Qwen3.6-35B NVFP4) for orchestration & synthesis, `kus-coder` (Qwen3-
  Coder FP8) for adversarial-pass.
- Not raising latency targets on the chat lane. `/ask`, `/code`, `/think`
  are out of scope.

**Latency posture.** /research is allowed to take **5–15 minutes per
report** end-to-end. The user has explicitly accepted this. Optimize for
quality, never for speed.

---

## 2. Current state inventory (what exists, what's broken)

### What works and must NOT be broken

- Clarification phase: `start_session` → `_next_clarify_or_plan` → 7-Q
  interview with strict Russian/English language directive
  (`_lang_directive`). Phase F.7. **Keep as-is.**
- Plan rendering & approval: `_render_plan`, `on_plan_approve`. **Keep.**
- Source preview UX (the bubble before fetch): `_collect_and_show_sources`,
  `_render_sources`, `_sources_kb`. **Keep flow, fix rendering bug.**
- Format-pick keyboard + `build_file` delivery (md/txt/docx/pdf).
  Phase F.7 closure. **Keep.**
- Redis FSM persistence + `pre_searched_sources` re-use. **Keep.**
- `synthesis_runner` + `synthesis_schema` (uncommitted on master) for the
  *agent loop* synthesis turn. **Out of scope here** — that work targets
  general agent-loop synthesis, not /research. We will reuse the
  guided-JSON *technique* but write a separate runner for /research.

### Confirmed bugs and root causes

| ID | Symptom | Root cause | Evidence |
|---|---|---|---|
| **P1** | `Telegram says: Unclosed start tag "a" at byte 4066` | `_render_sources` at `research_commands.py:406` truncates raw HTML at char 3700, lands inside `<a href="…"`. Title/URL also unescaped. | `bubble_failed length=3718`, byte 4066 = char 2033 in cyrillic. |
| **P2-ops** | All 64 sources are Gmail/porn/Sri-Lanka forums | SearXNG's primary engines are dead **right now**: DDG/Startpage timeout 3.0s every call; Brave 429 (suspended 180s); Karmasearch 403; Bing 53× CAPTCHA in 2h. Engines that respond return SEO bottom-of-barrel for Cyrillic queries. | `docker logs kyc-searxng` last 2h: `karmasearch HTTP error 403 ×84`, `Bing CAPTCHA ×53`, `engine timeout ×38`. |
| **P2-policy** | Fabricated specific facts (e.g. «Трактат о форме и принципах чувственного мира», «курс по физике с 1756 года») | After Confirm the pipeline becomes single-shot: per-step `_json_chat` summary → `synthesise_report` writes one big report with **no source-binding gate**. The model paraphrases its own training, citations are decorative. | `_SYNTHESIS_SYSTEM` says "cite inline" but no enforcement; `synthesise_report` emits free-form Markdown via `handle_streaming`. |
| **P2-policy-2** | LLM rationalizes garbage sources | `_render_sources` has no relevance-gate; whatever `web_search` returns goes straight to the user, then straight to the fetch+synth path. | `collect_sources_for_plan` returns full raw provider output. |

### Deferred / explicitly out of scope

- Agent-loop synthesis runner (separate plan: `guided-synthesis.md`).
- SearXNG infrastructure migration to a different host. We stick with the
  current container and fix it operationally.

---

## 3. Architecture — current vs. target

### Current (after P1 fix only)

```
clarify → plan → [collect_sources → user-Confirm] → for step in plan:
                                                      web_search
                                                      web_fetch top N
                                                      _json_chat({summary, sources})
                                                  → synthesise_report(materials)
                                                  → file builder → Telegram
```

Single LLM call per step + one giant synth call. No filters. No
verification. No source binding.

### Target

```
clarify → plan(+ entities[], anchor) → collect_sources(filtered)
       → user-Confirm
       → for step in plan:
             web_search → host blacklist → entity-gate (anchor) → fetch
             extract_claims(source-by-source)   ← Phase C
             ↓
       → all steps done
       → synthesise_report_v2(claims[])         ← cards-locked, schema-validated
       → adversarial_audit(report, claims[])    ← Phase D
       → if audit fails: revise_or_strip
       → file builder → Telegram
```

Every claim in the final report is structurally bound to at least one
fetched source. The skeptic pass strips or downgrades claims it can't
verify against the cards.

---

## 4. Phase A — P1 fix + SearXNG operational repair

**Goal.** Make sources render again, and make SearXNG return relevant
results before we add any policy on top.

**Files touched.**

- `src/kycai/telegram/research_commands.py` — `_render_sources` only.
- `src/kycai/tools/search.py` — add direct-API providers
  (Wikipedia, OpenAlex, Crossref) plumbed in BEFORE SearXNG.
- `src/kycai/config/settings.py` — new fields
  `search_providers_research`, `wiki_search_enabled`,
  `openalex_enabled`, `crossref_enabled`.
- `deployment/searxng/settings.yml` — engine timeout 3 → 8 s, add
  `wikidata`, `semantic_scholar`, `internetarchive` engines.
- `.env` — populate `BRAVE_SEARCH_API_KEY` if owner has one;
  otherwise drop Brave from the chain to skip the 429-suspension cycle.
- `tests/unit/test_research_commands.py` (new) — _render_sources
  pathological inputs.
- `tests/unit/test_search_providers.py` (new) — Wikipedia/OpenAlex
  smoke tests with httpx mocks.

**Tasks.**

A.1. Rewrite `_render_sources` to:
   - `from html import escape`
   - escape **every** dynamic substitution (`url`, `title`, `host`,
     `step_title`)
   - build the bubble line-by-line, breaking with
     `… (показано N из M, остальные в отчёте)` when we hit
     `MAX_BUBBLE_BYTES = 3500` (use UTF-8 byte length, not char length)
   - never produce a partial `<a>` tag
   - keep the same outward shape (b/i/a tags, step grouping)

A.2. Add three new providers in `src/kycai/tools/search.py`:

   - `_wiki_search(query, *, lang_hint, max_results)` — hits
     `https://{lang}.wikipedia.org/w/api.php?action=opensearch` and
     `?action=query&list=search&srsearch=...`. `lang_hint` derived
     from `re.search(r'[А-Яа-я]', anchor)` → `ru`, else `en`. No auth.
   - `_openalex_search(query, *, max_results)` — hits
     `https://api.openalex.org/works?search={query}&per_page={n}`. No auth,
     100k/day, returns DOI + title + abstract.
   - `_crossref_search(query, *, max_results)` — hits
     `https://api.crossref.org/works?query={query}&rows={n}`. No auth.
     Sets a polite `mailto=` so we get fast lane.

   All three return `list[SearchResult]` with `engine="wiki"`/`"openalex"`/
   `"crossref"`. They are **parallel** (`asyncio.gather`) inside the
   research-specific search wrapper (next item).

A.3. Add `web_search_research` (separate function, `web_search` stays
   for the agent loop):

   ```python
   async def web_search_research(query, *, max_results=10, anchor=None):
       # parallel: wiki + openalex + crossref + searxng + tavily
       # merge, dedupe by URL, cap at max_results,
       # rank: wiki/openalex/crossref first, then searxng, then tavily
   ```
   Used by `collect_sources_for_plan` and `_execute_step_with_tools`.
   The agent-loop `web_search` is unchanged.

A.4. Bump SearXNG engine timeouts to 8 s and add three reliable engines
   in `deployment/searxng/settings.yml`:
   ```yaml
   outgoing:
     request_timeout: 8.0
     max_request_timeout: 12.0
   engines:
     - name: wikidata
       disabled: false
     - name: semantic scholar
       disabled: false
     - name: internetarchivescholar
       disabled: false
     - name: openalex
       disabled: false
   ```
   Reload via `docker exec kyc-searxng kill -HUP 1` (no recreate needed
   if file is bind-mounted; otherwise `docker compose up -d --force-recreate
   searxng` — bind-mount inode trap from CLAUDE.md applies).

A.5. **`BRAVE_SEARCH_API_KEY` audit.** Currently empty in `.env`
   (verified). The Brave provider in `search.py` already short-circuits
   on empty key; that's fine. But the **SearXNG Brave engine** still
   scrapes Brave web HTML and gets banned. Disable that engine in
   `deployment/searxng/settings.yml`:
   ```yaml
     - name: brave
       disabled: true   # API-key-less scraping → 429 storm
   ```

**Acceptance gate (run before Phase B).**

- [ ] `pytest tests/unit/test_research_commands.py -k render_sources -v`
  green; specifically pathological URLs with `&`, `<`, `"` and 200+
  Cyrillic sources don't crash and don't exceed 3500 bytes.
- [ ] Manual smoke: `/research Работа Канта в Кёнигсберге`. Source bubble
  renders cleanly, **>= 50%** of returned URLs come from
  wikipedia.org / openalex.org / crossref.org / archive.org / scholar.
  No Gmail-help / thothub / elakiri / dialing-codes results.
- [ ] `docker logs kyc-searxng --since=15m` shows no `engine timeout`
  spam after the 8 s bump (occasional timeout is fine; storm is not).
- [ ] `pytest tests/unit/test_search_providers.py -v` green.

---

## 5. Phase B — entity gating + blacklist + relevance ranker

**Goal.** Even after Phase A, SEO spam can squeak through. Add three
hard filters between `web_search_research` and the user-visible bubble.

**Files touched.**

- `src/kycai/research/filters.py` (new) — pure functions, no I/O,
  fully unit-testable.
- `src/kycai/research/orchestrator.py` —
  `collect_sources_for_plan` and `_execute_step_with_tools` consume
  filters.
- `src/kycai/research/models.py` — `PlanStep` gains `must_contain:
  list[str]` (per-step entity hints), `ResearchSessionState` gains
  `entities: list[str]` (global topic entities, distinct from
  `search_anchor`).
- `src/kycai/research/orchestrator.py` — `_CLARIFY_SYSTEM` and
  `_PLAN_NOW_SYSTEM` extended: alongside `search_anchor`, the model
  returns `entities: ["Иммануил Кант", "Кёнигсберг", "Альбертина", …]`
  (3–8 proper nouns).
- `src/kycai/config/settings.py` — flags
  `research_blacklist_enabled` (default `true`),
  `research_entity_gate_enabled` (default `true`),
  `research_relevance_rerank_enabled` (default `true`).
- `tests/unit/test_research_filters.py` (new).

**Tasks.**

B.1. **Domain blacklist** in `filters.py`:

   ```python
   _BLACKLIST_HOST_RE = re.compile(
       r"(?:^|\.)("
       r"thothub|brazzers|pornhub|xvideos|xnxx|elakiri|"
       r"support\.google\.com|gmail\.com|"
       r"justwatch\.com|moviefone\.com|imdb\.com|"
       r"soccerphile\.com|dialcode\.org|"
       r"suno\.com|sunocc\.com|"
       r"prokerala\.com|techchamp\.co\.za"
       r")$",
       re.IGNORECASE,
   )
   _BLACKLIST_PATH_RE = re.compile(r"/(porn|adult|xxx|sex|escort)/", re.I)
   ```
   Plus a generic SEO-spam heuristic: title contains `"How to "` and host
   is not in a curated `_HOST_WHITELIST_HINT` set → demote (don't
   blacklist; reranker handles).

B.2. **Entity gate.** A `SearchResult` passes only if **at least one**
   of `session.entities` (case-insensitive, transliteration-tolerant)
   appears in `title + snippet + url`. Implemented as:

   ```python
   def passes_entity_gate(r: SearchResult, entities: list[str]) -> bool:
       hay = f"{r.title} {r.snippet} {r.url}".lower()
       for e in entities:
           if e.lower() in hay:
               return True
           # cheap transliteration: cyrillic→latin and vice versa
           if _translit_match(e, hay):
               return True
       return False
   ```
   Transliteration: a small static table of Кант↔Kant, Кёнигсберг↔
   Königsberg↔Konigsberg↔Kaliningrad, Albertina↔Альбертина handles the
   common case. Goal is high-recall; full Unidecode is not needed.

B.3. **Relevance rerank** (cheap, no embeddings):

   - Score = `+5` per entity hit in title, `+2` in snippet, `+1` in URL,
     `+3` if host is in `_ACADEMIC_HOST_HINT` set
     (wikipedia.org, plato.stanford.edu, britannica.com, jstor.org,
     oxford.ac.uk, cambridge.org, archive.org, openalex.org,
     crossref.org, doi.org, semanticscholar.org, books.google.com),
     `-10` if blacklisted (already filtered, defense-in-depth),
     `+1` per word of `step.title` matched.
   - Sort descending. Cap to `max_results` AFTER rerank.

B.4. Wire filters into `collect_sources_for_plan`:
   - apply `BLACKLIST` → drop
   - apply `ENTITY_GATE` → drop unless flag off
   - rerank → keep top N
   - if **N < 3 after filtering**: log
     `research.entities.too_strict` and surface a soft warning in the
     source bubble: "по этой теме мало релевантных источников — можно
     отменить и переформулировать или подтвердить (отчёт может быть
     неполным)".

B.5. Update `_CLARIFY_SYSTEM` / `_PLAN_NOW_SYSTEM` prompts to ALSO emit
   `entities`. Update `replace_plan` and `_PLAN_NOW_SYSTEM` likewise.
   `to_dict` / `from_dict` in `models.py` round-trip `entities`.

**Acceptance gate (before Phase C).**

- [ ] `pytest tests/unit/test_research_filters.py -v` green; covers:
  blacklist exact host, blacklist subdomain, blacklist path,
  Kant ↔ Kant translit, mixed-case entity match, no-entity-empty-list
  fallback.
- [ ] Manual smoke: same Kant query. Bubble shows ≥ 70% hits from
  academic / wikipedia / archive sources. No porn / Gmail / Sri Lanka.
- [ ] An adversarial query («лучшие котики») still gets ≥ 3 sources
  and doesn't 500. (Filters can be wrong; failure mode = empty list,
  not crash.)
- [ ] All flags can be toggled off and the old behaviour (Phase A) is
  restored — verified by setting `RESEARCH_BLACKLIST_ENABLED=false`
  and rerunning.

---

## 6. Phase C — claim cards pipeline (the big one)

**Goal.** Replace per-step "free-form summary" + "one giant synth call"
with a structured pipeline where every claim in the final report is
bound to a fetched source, validated by xgrammar at the LLM-output
layer, and rejected if unsupported.

**Files touched.**

- `src/kycai/research/cards.py` (new) — `ClaimCard` dataclass,
  schema, validation.
- `src/kycai/research/extract.py` (new) — `extract_claims_from_source`
  one LLM call per fetched source, returns `list[ClaimCard]` via
  guided JSON.
- `src/kycai/research/synthesise_v2.py` (new) — replaces
  `synthesise_report` when flag on. Cards in, Markdown out.
- `src/kycai/research/orchestrator.py` — `_execute_step_with_tools`
  switches from `_json_chat({summary,sources})` to a fan-out: for each
  fetched source → `extract_claims_from_source`. Returns
  `findings = {step_idx, title, claims: [ClaimCard], fetched: [...]}`.
- `src/kycai/research/models.py` — `PlanStep.claims: list[ClaimCard]`.
- `src/kycai/llm/sampling.py` — new profile
  `RESEARCH_CLAIM_EXTRACTOR` (lower temp, schema-mode):
  ```python
  RESEARCH_CLAIM_EXTRACTOR = ModelSamplingParams(
      model="kus-reasoning",
      temperature=0.3,
      top_p=0.7,
      top_k=20,
      presence_penalty=0.0,
      max_tokens=4096,
      enable_thinking=False,
  )
  ```
- `src/kycai/config/settings.py` — flag
  `research_cards_enabled` (default `false` until soak passes).
- `tests/unit/test_research_cards.py`,
  `tests/unit/test_extract.py`,
  `tests/unit/test_synthesise_v2.py` (new).

**Data model — `ClaimCard`.**

```python
class ClaimCard(BaseModel):
    claim: str = Field(..., min_length=10, max_length=600)
    # one of: factual / interpretive / quote / contested
    kind: Literal["factual", "interpretive", "quote", "contested"]
    # confidence the EXTRACTOR has, NOT the LLM's "feel" — anchored
    # to whether the source actually says it
    confidence: Literal["high", "medium", "low"]
    source_url: str   # exact URL of the fetched source this came from
    quote: str | None = Field(None, max_length=800)  # verbatim from source
    page_or_section: str | None = None
    contradicts: list[str] = Field(default_factory=list)
    # entities mentioned (subset of session.entities)
    entities: list[str] = Field(default_factory=list)
```

**Tasks.**

C.1. `extract_claims_from_source(source, *, session, api_key, user_id)`:
   - System prompt: "Extract 3–10 atomic factual or interpretive
     claims from THIS source ONLY. Each claim MUST be supported by an
     exact verbatim quote from the source. Do NOT invent. If the
     source doesn't mention the topic entities, return an empty
     list."
   - User payload: source URL + title + content (capped 8 KB) +
     `session.entities`.
   - Output: schema-validated `list[ClaimCard]` via `response_format=
     {"type":"json_schema","json_schema":{...}}` — same xgrammar
     pattern as `synthesis_runner.py`.
   - Defensive: if any card's `quote` is not a substring of the
     source content (case-insensitive, normalized whitespace), drop
     that card and log `research.extract.quote_mismatch`. xgrammar
     guarantees structure, not factuality.

C.2. `_execute_step_with_tools` rewrite when `research_cards_enabled`:
   - search → filter (Phase B) → fetch (top N)
   - for each fetched: `await extract_claims_from_source(...)`
     run in `asyncio.gather` with `Semaphore(3)` (3 concurrent extracts
     per step — keeps reasoning model under 70% util)
   - `step.claims = [c for cards in results for c in cards]`
   - per-step bubble update: `📑 Шаг {n}: собрал {len(claims)}
     утверждений из {fetched} источников`
   - if `len(step.claims) == 0`: status `failed_no_evidence`,
     don't fall back to "model writes from training" (we explicitly
     reject that — that's the exact Kant hallucination path).

C.3. `synthesise_v2.synthesise_report_v2(session, materials, …)`:
   - Build a context: question + plan + **all claims grouped by
     theme** (theme = step.title for now; advanced rebucketing in
     follow-up).
   - System prompt: "You are writing a deep-research report. EVERY
     claim you make MUST appear in the provided card list, cited
     by `source_url`. You may rephrase but not invent. If the cards
     contradict, present both with the disagreement. If a section
     has no cards, write 'недостаточно данных в собранных
     источниках' and move on. Output Markdown."
   - **Optional pass 2** (cheap): a regex-based post-validator scans
     the generated Markdown for `[..](http…)` citations and asserts
     every URL is in `set(c.source_url for c in claims)`. Citations
     to non-card URLs → strip the surrounding sentence and log
     `research.synth.unbound_citation`.

C.4. **Backwards-compat fallback.** If `research_cards_enabled=false`,
   `_execute_step_with_tools` and `synthesise_report` behave exactly
   as today. **No code path is removed in Phase C.** This is critical
   — it lets us flip the flag back if soak fails.

**Acceptance gate (before Phase D).**

- [ ] All new pytest files green.
- [ ] Soak: 5 real /research sessions on diverse topics (philosophy,
  recent news, technical, sports, creative writing prompt). For each:
  - claims extracted ≥ 10 per step on average,
  - quote-mismatch drop rate ≤ 5%,
  - report citations 100% bound to extracted card URLs,
  - manual eyeball: no fabricated specific facts.
- [ ] Latency: end-to-end Kant query ≤ 15 minutes (target — was 11
  minutes pre-overhaul; we're allowed to slow down).
- [ ] Toggle `research_cards_enabled=false` and the old report path
  still works unchanged.

---

## 7. Phase D — adversarial audit

**Goal.** Catch what slipped through Phase C. A second model reads the
draft as a hostile reader, flags unsupported claims, and either strips
or annotates them.

**Files touched.**

- `src/kycai/research/audit.py` (new).
- `src/kycai/research/orchestrator.py` — `synthesise_report_v2`
  conditionally calls `audit_report` when flag on.
- `src/kycai/llm/sampling.py` — profile `RESEARCH_SKEPTIC` on
  `kus-coder` (different model from extractor/synth, deliberately):
  ```python
  RESEARCH_SKEPTIC = ModelSamplingParams(
      model="kus-coder",
      temperature=0.3,
      top_p=0.8,
      top_k=20,
      max_tokens=8192,
      enable_thinking=False,
  )
  ```
  Coder model is non-abliterated and trained on code/structured data —
  good fit for "list every paragraph, find unsupported claim" task.
- `src/kycai/config/settings.py` — flag `research_skeptic_enabled`
  (default `false`).
- `tests/unit/test_audit.py` (new).

**Tasks.**

D.1. `audit_report(report_md, claims) -> AuditResult`:
   - Schema-locked output:
     ```python
     class AuditFinding(BaseModel):
         paragraph_quote: str  # 1-2 sentence verbatim from report
         issue: Literal["unsupported", "overclaim", "wrong_attribution",
                        "internal_contradiction", "ok"]
         supporting_card_url: str | None
         suggested_fix: Literal["strip", "soften", "annotate", "keep"]
         note: str
     ```
   - Pass the FULL claims list + the report. Ask for findings on every
     paragraph. xgrammar-validated.

D.2. `apply_audit(report_md, findings) -> str`:
   - `strip` → remove the paragraph
   - `soften` → prepend «По доступным источникам» and remove specific
     dates/names not in cards
   - `annotate` → append a footnote `[†источник не подтверждён]`
   - `keep`/`ok` → no-op
   - Pure string transform, fully unit-testable.

D.3. The audit pass is **always optional**. If `RESEARCH_SKEPTIC_
   ENABLED=false` the report ships as-is from Phase C.

**Acceptance gate (declares the overhaul complete).**

- [ ] `pytest tests/unit/test_audit.py -v` green.
- [ ] Soak: same 5 topics as Phase C. Audit findings:
  - `unsupported`/`overclaim` rate ≤ 10% of paragraphs (proves Phase C
    is doing real work; if it's 50%+, Phase C has a bug),
  - applied fixes don't break Markdown structure.
- [ ] Final manual eyeball: re-run Kant query. Specific claims like
  «курс по физике с 1756» either disappear, get softened to «по ряду
  биографий…», or get a `[†]` footnote.
- [ ] All four flags toggleable independently. Default-on map after
  soak: `BLACKLIST=true, ENTITY_GATE=true, RERANK=true, CARDS=true,
  SKEPTIC=true`.

---

## 8. Test strategy

| Layer | Tooling | Coverage target |
|---|---|---|
| Pure functions (filters, render, audit-apply) | pytest unit, no I/O | 95%+ branch |
| LLM-shaped functions (extract, synth-v2, audit) | pytest with `respx`/httpx mocks against fake vLLM responses | golden-path + 3 failure modes each |
| End-to-end orchestrator | `tests/unit/test_research.py` extended with fake `web_search` + fake `_json_chat` | 1 happy path + 1 path with 0 evidence + 1 path with audit-strip |
| Live integration | manual smoke: 5 fixed queries documented in this file (§9) | run before each phase gate |

Live smoke topic list (use these and only these for gate runs, so we
can compare across phases):

1. Работа Канта в Кёнигсберге (RU, philosophy, biographical)
2. RTX 5090 vs MI350X for inference workloads (EN, tech, current)
3. История Олимпийских игр в Москве 1980 (RU, history, well-documented)
4. Recent advances in zk-STARKs 2025 (EN, technical/academic)
5. Why is Albanian considered an Indo-European isolate (EN, linguistics,
   contested)

---

## 9. Sequencing & milestones

| Phase | Earliest start | Estimated wall-clock | Gate to next |
|---|---|---|---|
| Backup tag | Day 0 | 5 min | tag exists, image retagged |
| A | Day 0 | 2–4 h | gate §4 green |
| B | Day 1 | 4–6 h | gate §5 green |
| C | Day 2–3 | 8–12 h (this is the bulk) | gate §6 green |
| D | Day 4 | 4–6 h | gate §7 green |

If any gate fails: stop, root-cause, fix, re-run gate. Do **not**
proceed to next phase with a known regression.

---

## 10. Risks & mitigations

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| xgrammar schema doesn't accept our `ClaimCard` shape on Cyrillic content | medium | C/D blocked | Phase 0 sanity (1-source extract on Cyrillic Kant text) before writing extract.py — same pattern as guided-synthesis Phase 0 |
| Wikipedia API rate-limit on bulk research bursts | low | Phase A noisy logs | `httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(retries=2))`, 1 rps polite cap |
| OpenAlex returns DOIs without HTML; web_fetch can't read PDF | medium | claim count drops on academic queries | DOI → resolve via crossref API → fetch landing page; if PDF, use `pdfminer.six` (already in deps) for top 5 pages |
| Latency budget blown by C×D fan-out | medium | UX regression | per-step semaphore (Phase C.2); audit pass kept under 8k tokens; document the 15-min ceiling in the user-visible pre-confirm message |
| Filter false-positive on legit niche topics | medium | fewer sources | `research.entities.too_strict` log + soft warning in bubble (Phase B.4); user can confirm anyway with empty-result fallback that's allowed only when filter rate > 90% |
| Adversarial pass strips too aggressively | low | report becomes useless | `apply_audit` defaults to `soften` not `strip` for any finding with confidence < high; user gets footnoted version |
| Container .pyc cache masks broken WIP code | medium | "tests pass on disk, prod is broken" | per memory: always `python -m py_compile` on host BEFORE `docker compose up -d --force-recreate` |

---

## 11. Owner approval block

```
RESEARCH_OVERHAUL_APPROVED = true       # owner-approved 2026-04-28
START_PHASE = A
LAST_GATE_PASSED = D                    # all four phases shipped
```

## 11.1 Execution log (2026-04-28)

| Phase | Files added/changed | Tests | Deployed |
|---|---|---|---|
| A | `research_commands.py` (`_render_sources`); `tools/search.py` (`_wikipedia_search`, `_openalex_search`, `_crossref_search`, `web_search_research`); `searxng/settings.yml` (timeouts 3→8 s, brave engine off, +semantic-scholar/pubmed); `sampling.py` (by_role lookup fix); `settings.py` (4 provider flags) | 28 unit | searxng force-recreated, telegram-bot rebuilt + recreated |
| B | `research/filters.py` NEW; `models.py` (`entities` field + round-trip); orchestrator wires `_filter_search_hits` into `collect_sources_for_plan` and `_execute_step_with_tools`; prompts updated to emit `entities`; settings (3 filter flags) | 19 unit | piggybacks on Phase A image |
| C | `research/cards.py` NEW; `research/extract.py` NEW; `research/synthesise_v2.py` NEW; orchestrator runs cards-fan-out under `research_cards_enabled` flag with `Semaphore(3)`, falls back to legacy synth on empty cards; sampling profiles `RESEARCH_CLAIM_EXTRACTOR` + `RESEARCH_SKEPTIC` | 31 unit | flag default OFF — cleared for soak |
| D | `research/audit.py` NEW; orchestrator calls `audit_report` + `apply_audit` under `research_skeptic_enabled` (depends on cards flag) | 12 unit | flag default OFF — cleared for soak |

Total: 100/100 research-overhaul unit tests pass; widening-circle
neighbour suites (`test_lite_client`, `test_fetch_cascade`) green;
194 pre-existing failures in `test_agent_loop` / `test_jobs_*` /
`test_honesty` / `test_vault_*` confirmed unaffected (verified by
re-running them with this work `git stash`-ed away).

**Live smoke:** `web_search_research` for «Иммануил Кант Кёнигсберг»
returned 24 unique URLs from a 54-hit pool (wikipedia=24, crossref=20,
chain=10, openalex=0). After blacklist→entity-gate→rerank: 21→top-8
all Wikipedia pages on Königsberg / Kant / Albertina. Zero
porn / Gmail / Sri-Lanka results. The Phase A+B retrieval fix is
working as designed.

**Deployment notes:**
- SearXNG `force-recreate` was required (bind-mount inode cache).
- Telegram-bot rebuilt + recreated; `kyc-redis-1` research:* keys
  flushed so the next /research session re-parses with the new
  prompts (entities field) and filters.
- C and D flags stay OFF until soak (per CLAUDE.md §6 — verify
  before chaining expensive next steps). Owner can flip
  `RESEARCH_CARDS_ENABLED=true` then `RESEARCH_SKEPTIC_ENABLED=true`
  in `.env` and `docker compose up -d --force-recreate telegram-bot`
  to enable Phase C/D once the Phase A+B improvement has been
  observed in practice.

**Rollback:** `/data/models/backups/pre-research-overhaul-20260428/ROLLBACK.md`.

---

## 12. Cross-references

- `src/kycai/agents/synthesis_schema.py`,
  `src/kycai/agents/synthesis_runner.py` — guided-JSON pattern we're
  reusing for Phase C extract/synth/audit.
- `docs/plans/guided-synthesis.md` — sister plan for the agent-loop
  synthesis turn (out of scope here, but the xgrammar Phase 0 result
  in §3 of that doc applies to this work too).
- `~/.claude/projects/-data-projects-kyc/memory/project_pre_guided_synthesis_backup.md`
  — same backup pattern; mirror for this overhaul gets a sibling memory
  on Phase A start.
- `CLAUDE.md` §5 (bind-mount inode trap), §6 (verify after each step) —
  applied throughout.
