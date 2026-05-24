# Phase 5.4 — Two-step search→fetch + relevance hardening

**Status**: 🔴 **REOPENED 2026-04-20 21:45 UTC** — automated smoke gave false green;
human smoke (6 production queries) found 3 real bugs. Continued work
tracked in Phase 5.5 ticket.

**Prior status**: Open (follow-up to Phase 5.3 smoke tests, 2026-04-20)
**Estimated scope**: 3-4 commits, 1 session.
**Prerequisite**: Phase 5.3 closed (`0362c53` HEAD, bot live in polling mode).

## Motivation

Phase 5.3 smoke tests over 5 real Telegram queries exposed that
snippet-based search is insufficient for factual answers:

| # | Query | Symptom |
|---|---|---|
| 1 | "Какой курс биткоина?" | Top URLs correct (CoinMarketCap, Coinbase), but LLM cited stale $68-75k from snippets — snippet doesn't contain current price |
| 2 | "Кто сейчас президент Украины?" | `likely_yes` heuristic hit but LLM answered from memory, no Sources block |
| 3 | "Кто сейчас президент Венесуэлы?" | Correct (Delcy Rodríguez, acting since 2026-01-05) — snippet HAD the fact |
| 4 | "Какой курс ETH?" | LLM parroted stale $2316 from snippet |
| 5 | "Погода в Казани" | SearXNG returned academic papers about 1552 Siege of Kazan; LLM hallucinated weather with those URLs as "Sources" |

Documented behaviour from upstream docs:
- **SearXNG** issues #4064, #4279, #4513 — snippets are deliberately truncated; no API param to get full content. Maintainers confirm "won't fix".
- **Jina Reader** — separate API, must be called per-URL to get full page content.
- **Current Phase 5.3** — `web_search` returns snippets; `web_fetch` exists but is not instructed to be used as a follow-up.

## Fix 2 — Two-step search→fetch pattern (highest priority)

Update `src/kycai/agents/system_prompts.py` for `signal=strong_yes`
to teach the model to always follow up search with fetch for factual
queries. Draft prompt addition:

```
IMPORTANT two-step pattern:
1. Call web_search to find relevant URLs.
2. ALWAYS call web_fetch on the top 2-3 URLs to get full content.
3. Answer ONLY from fetched content, NEVER from search snippets alone.

For factual queries about numbers, prices, current events, dates —
snippets are insufficient. You MUST fetch full pages.

Exception: if search snippets contain the complete answer (rare, e.g.
a role-holder fact), you may skip fetch. Default is fetch.
```

Few-shot example chain:

```
User: "Какой курс биткоина?"
Model: calls web_search("bitcoin price") → [CoinMarketCap, Coinbase, ...]
Model: snippets say "price chart" but no current number → calls web_fetch(coinmarketcap_url)
web_fetch returns: "BTC price: $107,234 (+2.3% 24h)..."
Model answers: "Текущий курс биткоина: $107,234 (по CoinMarketCap)."
```

Expected new test cases in `tests/unit/test_system_prompts.py`:
- `test_strong_yes_prompt_mentions_web_fetch_followup`
- `test_strong_yes_prompt_discourages_snippet_only_answers`

## Fix 4 — Map signal → force_tool_use automatically

Current (`agent_loop.py:175`): `tool_choice` only becomes `"required"`
when caller sets `force_tool_use=True`. Plain-text handler + `/ask`
pass `force_tool_use=False`, so `likely_yes` and `strong_yes` both
fall back to `tool_choice="auto"` — LLM may skip.

Proposal:

```python
# At top of the loop, derive default force based on signal:
auto_force = assess.signal == "strong_yes"
effective_force = force_tool_use or auto_force
# Then in the loop:
tool_choice = "required" if (iteration == 1 and effective_force) else "auto"
```

Open question: should `likely_yes` also force? Leaning NO — it's
"probably stale, consider searching"; forcing would over-trigger on
borderline queries. But verify once Fix 2 lands.

Tests:
- `test_strong_yes_signal_implicitly_forces_first_tool_call`
- `test_likely_yes_signal_keeps_tool_choice_auto`

## Fix 3 — Kazan weather relevance (investigate, maybe no-op)

Current SearXNG probe returns clean Yandex/Gismeteo results (verified
2026-04-20 20:45 UTC). The academic-paper failure seen during the
smoke test did not reproduce. Possibilities:

1. Transient engine-availability skew (Bing rate-limited mid-test,
   fell through to ddg/tavily which returned irrelevant academic links).
2. Query phrasing difference (smoke test may have used a different
   word order than the probe).

Action: add a weather-specific regression in
`tests/integration/test_search_live.py`:

```python
@pytest.mark.integration
async def test_weather_query_ru_returns_weather_sites():
    r = await web_search("погода казань сегодня")
    domains = {urlparse(x.url).netloc for x in r}
    # At least one known weather site in top-5.
    known = {"yandex.ru", "gismeteo.ru", "meteoservice.ru",
             "world-weather.ru", "ru-meteo.ru"}
    assert domains & known, f"no weather sites in results: {domains}"
```

If this flakes under load, fall back to categorical hint: if query
matches `r"\b(погода|weather|temp)\b"`, pass `categories="general"` +
shortlist engines in `_searxng_search` params. Left as TODO inside the
fix commit.

## Fix 1 — No action (verified)

`web_fetch` is registered both in `tool_definitions.get_all_tools`
and in `tool_executor.TOOL_EXECUTORS`. Nothing to change; keep the
smoke-test script above as a guard in CI.

## Implementation plan (proposed commit split)

```
1. feat(agents): two-step search→fetch in strong_yes system prompt
2. feat(agents): map strong_yes signal → force_tool_use=True
3. test(integration): weather-domain sanity + two-step pattern matrix
4. docs(ops): Phase 5.4 rollout postmortem
```

Estimated: 150-250 LOC, ~1 hour implementation + ~20 min smoke re-test.

## Acceptance criteria

Re-run the 5 smoke queries after Fix 2 + Fix 4 land. Expect:

1. "курс биткоина" → search + fetch(top-2) → answer cites **current**
   price from fetched page content (≠ snippet number).
2. "президент Украины" → tool_choice auto picks search (prompt
   escalation), Sources block present.
3. "президент Венесуэлы" → still correct (regression check).
4. "курс ETH" → same shape as #1, current number.
5. "погода казань" → top-5 weather domains, answer quotes one.

Grafana delta:
- `kycai_tool_requests_total{tool="fetch",outcome="ok"}` starts
  climbing in proportion to `tool="search"` (currently 0).
- `kycai_search_missed_total` stays at 0 (already good).
