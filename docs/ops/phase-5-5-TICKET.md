# Phase 5.5 — Weather tool, Sources hygiene, anti-hallucination, Trafilatura fallback

**Status**: Open (2026-04-20, reopens Phase 5.4 after production human smoke)
**Estimated scope**: 5 commits, 1 session.
**Prerequisite**: Phase 5.4 code landed (`f7c9e48` HEAD).

## Motivation

Production human smoke of 6 queries against the live Telegram bot
showed a **3/6 correctness rate** (50%). The automated smoke in
`scripts/phase_5_4_smoke.py` passed 5/5 for the same window. The gap is
fundamental: my regex-based "response_must_match_any" assertions cannot
detect **hallucination mixing** (real facts + invented details), stale
data inside valid format, or search-URL pollution inside Sources. Human
verification caught what mechanical checks could not.

### The three bugs

**A. Kazan weather off by 10°C**

| | Bot | Ground truth (Open-Meteo) |
|---|---|---|
| Temperature | +14°C | +4.4°C |
| Conditions | пасмурно | light rain |

Root cause: `web_fetch` on `yandex.ru/pogoda/…` via Jina Reader likely
returned a **cached skeleton** or the JS-rendered widget wasn't filled
— Jina has no headless browser; Trafilatura wouldn't help either
because the temperature DOM node is populated by client-side JS.

**B. Search-engine URL in Sources + partial hallucination (Kazan cinema)**

- Sources listed `wap.yandex.com/search?text=…` — literally a Yandex
  *search page*, not a content URL. LLM self-cited its own query URL.
- Response mentioned "Ryan Gosling в Проекте Конец света". In 2026-04
  Gosling is promoting *Project Hail Mary*, not a fictional "End of
  the World". Classic mix: the fetched page probably mentioned Gosling
  + an unrelated movie title; LLM welded them into a non-existent film.

**C. Hallucinated LLM model in "uncensored LLMs" query**

- Bot listed `XORTRON.LARGE (123B)`. The model does not exist —
  zero HuggingFace / Ollama / web results. The term "Criminal версии"
  also fictional.
- Real parts: Dolphin 3.0 Mistral 24B, Eric Hartford. The LLM
  summarised a fetched list, then *extended* it with invented entries.

## Four-commit plan

### Commit 1 — feat(tools): weather_fetch tool

Add `src/kycai/tools/weather.py` with a single async function:

```python
async def weather_fetch(location: str) -> dict:
    async with httpx.AsyncClient(timeout=10, trust_env=False, proxy=...) as c:
        r = await c.get(f"https://wttr.in/{quote(location)}?format=j1")
        r.raise_for_status()
        return r.json()
```

Register as a new OpenAI-tool schema alongside `web_search` / `web_fetch`.
Tool description: "Use this for current weather conditions. PREFER over
web_search + web_fetch — direct API, no HTML parsing, always fresh."

Heuristic hook: when `assess_search_need.reason` starts with `weather_`,
system prompt gains a line: "For weather queries, call `weather_fetch`
directly; web_search is a fallback if weather_fetch fails."

### Commit 2 — fix(agents): filter search-engine URLs from Sources

`src/kycai/agents/agent_loop.py`:

```python
_SEARCH_URL_RE = re.compile(
    r"(?:yandex\.com/search|google\.com/search|bing\.com/search|"
    r"duckduckgo\.com/\?q=|/search\?(?:q|query|text)=|/cgi/search)",
    re.IGNORECASE,
)
def _is_search_url(u: str) -> bool:
    return bool(_SEARCH_URL_RE.search(u))

# When accumulating tool_urls — skip these:
for r in result["results"]:
    if _is_search_url(r["url"]):
        continue
    tool_urls.append(...)
```

Also strip any `?utm_…` / `?ref=…` tracking params from stored URLs.

Test: `test_search_url_patterns_filtered` + `test_tracking_params_stripped`.

### Commit 3 — fix(agents): strict-list-mode for enumeration queries

Add to `system_prompts._TWO_STEP_SECTION` (and/or a new section shown
when the query matches a list-request pattern — "какие", "list of",
"top N", "examples of"):

```
LIST-MODE RULE:
When the fetched content contains a structured list (models, movies,
products, ranked items):
1. Enumerate ONLY items explicitly present in the fetched source.
2. NEVER add "similar examples" from your memory — even if plausible.
3. If the user asks for more items than the source contains, reply:
   "Источник содержит N пунктов. Для большего количества —
   попробуйте уточнить запрос."
4. Inventing a product/model/movie name is a CRITICAL violation.

Positive example (3 items fetched, user asked for 5):
→ enumerate the 3 real + append the refusal line.

Negative example (what you must NOT do):
→ "here are 5 models: A, B, C, D, E" when only A, B, C were fetched.
```

Test: mock `web_fetch` to return known 3-item list; agent prompt says
"give me 5"; assert response contains **exactly** the 3 real titles +
the refusal line, and no 4th/5th invented name.

### Commit 4 — feat(tools): Trafilatura fallback for JS-light sites

Per Phase 5.4 ticket §Out-of-scope. Wraps `web_fetch`:

```python
async def web_fetch(url):
    try:
        return await _fetch_via_jina(url)
    except (FetchUnavailable, HTTPError):
        inc_metric("fetch_fallback_to_trafilatura")
        return await _fetch_via_trafilatura(url)
```

Trafilatura handles static HTML (news, wiki, forums) cleanly. Does NOT
help JS SPAs (crypto exchanges, weather widgets) — that's why Commit 1
exists for weather specifically. Add `trafilatura>=2.0.0` to deps.

New metric: `kycai_fetch_backend_wins_total{backend="jina"|"trafilatura"}`.

### Commit 5 — feat(tests): hallucination-detection smoke

Replace regex-match-only assertions with **ground-truth cross-check**:

- **Weather**: fetch Open-Meteo for the same lat/lon, assert bot
  temperature is within ±3°C of ground truth (not just "contains °C").
- **Crypto**: already have CoinGecko ground truth — tighten to require
  the bot number is within ±5% of it (not just "matches $XXX,XXX").
- **List queries**: mock the backend so `web_fetch` returns a known
  3-item list; assert response doesn't contain any OTHER item names
  that look like models (uppercase acronyms).
- **Sources hygiene**: every URL in the final Sources block must NOT
  match `_SEARCH_URL_RE`.

Expected initial result: **all 3 reopened bugs flagged**; fixes 1-3
bring the suite back to green.

### Acceptance

```
Automated smoke (scripts/phase_5_5_smoke.py):
  weather_fetch tool called for weather queries — verified
  bot temperature within ±3°C of Open-Meteo for 3 cities
  no search URLs in Sources for 5 probe queries
  list-mode: bot enumerates exactly N items for known-N source
  trafilatura fallback path triggered at least once in the run
  crypto price within ±5% of CoinGecko
```

Plus manual human re-run of the 6 queries that exposed the bugs:
Kazan weather, NYC weather, Kazan cinema, uncensored LLMs, ETH, Борщ.

## Non-goals

- **Don't** tune my regex in `phase_5_4_smoke.py` to make failing
  cases pass — it's a low-signal harness by design. Phase 5.5 builds
  a new one.
- **Don't** try to block ALL hallucination — open problem. Focus
  narrowly on the 3 failure modes production surfaced.
- **Don't** replace Jina with Trafilatura — JS-heavy pages need Jina.
  The two coexist.
