# 4-layer auto-detection — how the search agent decides

This is the architecture doc for developers working on or debugging
KycAI's web-search integration (Phase 5.3).

## High-level flow

```
user message
     │
     ▼
┌───────────────── L1: heuristic pre-router ─────────────────┐
│ kycai.agents.router_heuristic.assess_search_need         │
│   Runs before the LLM — pure Python regex, <1ms.           │
│   Returns (signal, reason, matched).                       │
│     signal ∈ {strong_yes, likely_yes, likely_no, neutral}  │
│   Emits kycai_heuristic_signals_total{signal}            │
└────────────────────────────────────────────────────────────┘
     │
     ▼
┌───────────────── L2: system prompt + tool surface ─────────┐
│ kycai.agents.system_prompts.build_system_prompt(signal)  │
│   Variant directive (MUST / consider / NOT needed / …)     │
│   + current date + YEAR MISMATCH RULE with explicit years  │
│   + 17 few-shots incl. false-positive TRAPs                │
│   + citation requirement                                   │
│ kycai.agents.tool_definitions.get_all_tools(current_date)│
│   JSON schemas for web_search / web_fetch.                 │
│   Descriptions bake in the date so staleness guidance is   │
│   redundantly present (belt-and-suspenders with system).   │
└────────────────────────────────────────────────────────────┘
     │
     ▼
┌───────────────── L3: LLM with tool_choice ─────────────────┐
│ kycai.agents.agent_loop.handle_tooled_conversation       │
│   tool_choice = "required" if (iter==1 and force) else     │
│                 "auto"                                     │
│   loops up to max_iterations                               │
│   For each tool_call:                                      │
│     safe_json_parse on args                                │
│     TOOL_EXECUTORS[name](args, user_id=..., redis=...)     │
│   Assistant msgs with tool_calls MUST keep content=None    │
│   (not "" — strict OpenAI-compat providers treat these     │
│   differently; Vercel AI SDK #12389, goose #6717).         │
└────────────────────────────────────────────────────────────┘
     │
     ▼
┌───────────────── L4: post-processing safety nets ──────────┐
│ Sources auto-inject: if tools were used and the answer     │
│   lacks "Sources:" heading, we append deduped top-5 URLs.  │
│ strong_yes + no-search → increment                         │
│   kycai_search_missed_total, log WARNING for triage.     │
└────────────────────────────────────────────────────────────┘
```

## Security gates inside each tool call

The executor (`kycai.agents.tool_executor`) runs this pipeline per
tool invocation:

```
args validation (types + length cap + enum)
  ├─ fail → {"error": "invalid_arguments" | "query_too_long" | …}
  │
quota PEEK (read-only)
  ├─ at-limit → {"error": "quota_exceeded"}
  │
guardrail check (harmful_query for search, SSRF for fetch)
  ├─ block → record_guardrail_block, charge quota,
  │          {"error": "policy_block"}   // opaque — no reason leak
  │
backend execute (kycai.tools.search.web_search / web_fetch)
  ├─ SearchUnavailable / FetchUnavailable
  │    → NO quota charge (our outage, not user's fault)
  │    → {"error": "service_unavailable"}
  │
success: mask_pii → charge quota → record_tool_call(outcome="ok")
  → {"results": [...]} or {"content": "..."}
```

## False-positive disarming

Three places reinforce the same decision:

1. **L1 heuristic** — `likely_no` patterns (`\bистори\w+`, `что\s+такое`,
   coding-verb + coding-noun) win over any `strong_yes` match. Ordering:
   likely_no → year_mismatch → strong_yes → likely_yes → neutral.
2. **L2 few-shots** — two TRAP examples land just before the neutral
   cool-down so they're in the most-recent region of the context:
   *"что такое курс валют в экономике"* → NO search,
   *"напиши функцию для парсинга новостей"* → NO search.
3. **L3 tool description** — `build_web_search_tool` description quotes
   the second TRAP verbatim so the model sees the anti-pattern at
   tool-selection time too.

## Phase 5.5 additions

**`weather_fetch` tool** — direct API (wttr.in → Open-Meteo fallback)
runs for any query matching `WEATHER_INTENT_PATTERNS` in
`src/kycai/tools/weather.py`. System prompt (`_WEATHER_NUDGE`)
instructs the model to prefer it over `web_search + web_fetch`, since
yandex.ru/pogoda and gismeteo return JS-skeleton HTML that Jina/
Trafilatura cannot render. Same quota bucket as `fetch`.

**LIST-MODE rule** — when the query matches `_LIST_INTENT_RE` (top/
list/examples/перечисли/…) the system prompt gains an explicit
"enumerate ONLY items explicitly present in the fetched source"
section with ✓ CORRECT / ✗ WRONG few-shots naming `XORTRON` as the
anti-pattern. Live in `src/kycai/agents/system_prompts.py`.

**Trafilatura fallback** — `web_fetch` tries Jina first; on HTTP
error (451 geo-block, 5xx, timeout) falls back to direct httpx +
`trafilatura.extract(output_format="markdown")`. Static pages (news/
wiki/forums) work there; JS SPAs still need Jina via proxy.
Backend choice recorded by `kycai_fetch_backend_wins_total{backend}`.

**Search-URL filter** — `_SEARCH_URL_RE` in `agent_loop.py` strips
`/search?q=…`, `wap.yandex.com/search?text=…`, `duckduckgo.com/html`
etc. out of the L4 Sources accumulator. Tracking params (`utm_*`,
`fbclid`, `gclid`, `yclid`, `mc_eid`, `ref`) are stripped at the same
step so duplicate URLs dedup correctly.

**Mihomo HTTP proxy** — `web_fetch`, `weather_fetch`, and aiogram's
outbound Telegram API calls all route via `settings.telegram_proxy_url`
(default `http://host.docker.internal:7890`). Jina + Telegram both
geo-block the bridge IP with HTTP 451; the proxy exit IP is clean.
Require `aiohttp-socks` dep for aiogram's `AiohttpSession(proxy=...)`.

## Phase 6A additions

**Eval pipeline** — 40-query golden dataset runs daily (ofelia sidecar
`kyc-eval-cron`, schedule `0 6 * * *`) against live `handle_tooled_
conversation`. Ground truth via CoinGecko / Open-Meteo / Wikipedia.
Per-category accuracy pushed to `kyc-pushgateway` (batch-job metrics;
subprocess Prom registry dies with the process). Dashboard
`Phase 6A — Eval Trends`. Alerts in
`prometheus/rules/phase_6a_eval.yml`.

## Observability counters (Prometheus)

| Metric | Labels | Source |
|---|---|---|
| `kycai_heuristic_signals_total` | `signal` | L1 |
| `kycai_tool_requests_total` | `tool, outcome` | executor |
| `kycai_tool_latency_seconds` | `tool` | executor |
| `kycai_guardrail_blocks_total` | `category` | executor |
| `kycai_search_provider_wins_total` | `provider` | `tools.search` |
| `kycai_search_missed_total` | — | L4 |
| `kycai_search_without_fetch_total` | — | L4 (Phase 5.4) |
| `kycai_fetch_backend_wins_total` | `backend` | `tools.search` (Phase 5.5) |
| `kycai_agent_loop_iterations` | — (histogram) | L3 |
| `kycai_eval_accuracy` | `category` | Phase 6A (gauge) |
| `kycai_eval_queries_failed_total` | `category` | Phase 6A |
| `kycai_eval_last_run_timestamp` | — | Phase 6A |

Dashboards:
- `grafana/dashboards/phase-5-3-web-search.json`
- `grafana/dashboards/phase-6a-eval-trends.json`

Alerts:
- `prometheus/rules/phase_5_3_web_search.yml`
- `prometheus/rules/phase_6a_eval.yml`

## Why this layering?

Each layer has a different failure mode, and layering means one layer's
drift doesn't compound with another's.

- L1 is deterministic regex — can't hallucinate, easy to test (43 cases
  in `tests/unit/test_router_heuristic.py`). But it has false positives
  and negatives.
- L2 provides the model with explicit directives so tool-choice isn't
  pure inference from context.
- L3 is the LLM — most flexible, most opaque. Gets guardrailed inputs
  and tool dispatch from the executor.
- L4 is the cleanup — catches missing citations and instruments the
  strong_yes-but-no-search failure mode for alerting.

## Testing checkpoints

```
tests/unit/test_router_heuristic.py    → L1 classification (43)
tests/unit/test_system_prompts.py       → L2 prompt shape    (22)
tests/unit/test_tool_definitions.py     → L2 tool schemas    (4)
tests/unit/test_tool_executor.py        → executor pipeline  (17)
tests/unit/test_agent_loop.py           → L3/L4 loop         (16)
tests/integration/test_phase_5_3_e2e.py → full matrix (RUN_INTEGRATION=1)
```
