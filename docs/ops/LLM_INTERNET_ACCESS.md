# LLM Internet Access — State

Last audited: 2026-04-20 (Phase 5.3 delivery).

## TL;DR

**Live — 4-layer defense, monitored, documented.**

The stack that was audited as "partial — capability present, implementation
dead" on 2026-04-20 morning is now shipped:

1. **SearXNG + Valkey** deployed as internal metasearch behind the
   KycAI network (`kyc-searxng`, `kyc-valkey`). JSON API verified
   returning 20+ results for representative queries.
2. **4-provider search backend** — `kycai.tools.search.web_search`
   tries SearXNG → Brave → DDG → Tavily in the order set by
   `SEARCH_PROVIDER_ORDER`.
3. **Jina Reader fetch** — `kycai.tools.search.web_fetch` with SSRF
   protection, PII masking, and content truncation.
4. **Agent loop with 4-layer auto-detection** — pre-routing heuristic,
   signal-dispatched system prompt, LLM `tool_choice`, post-processing
   Sources auto-inject + strong_yes-no-search alerting.
5. **Telegram commands** — `/ask` (auto-detect), `/search` (force), both
   tenancy-aware via LiteLLM virtual keys (Phase 5.1 reuse).
6. **Observability** — 7 new Prometheus counters + histogram, a Grafana
   dashboard, 4 alert rules, 2 runbooks.
7. **Security** — harmful-query blocklist, SSRF guard, per-user daily
   quotas, structured audit, content PII masking.

Model-side prerequisites also handled: both `kus-reasoning` and
`kus-coder` switched from `qwen3_coder` / `hermes` to `qwen3_xml`
tool-call parser (mitigates CVE GHSA-79j6-g2m3-jgfw and fixes the
coder parser mismatch that was documented in the original audit).

## Architecture

See [docs/dev/AUTO_DETECTION.md](../dev/AUTO_DETECTION.md) for the
4-layer diagram and per-component responsibilities.

## User-facing commands

See [docs/users/BOT_COMMANDS.md](../users/BOT_COMMANDS.md).

## Operational surface

| Thing | Path |
|---|---|
| SearXNG config | [deployment/searxng/settings.yml](../../deployment/searxng/settings.yml) |
| Compose services | `valkey` + `searxng` blocks in [docker-compose.yml](../../docker-compose.yml) |
| Prometheus alerts | [prometheus/rules/phase_5_3_web_search.yml](../../prometheus/rules/phase_5_3_web_search.yml) |
| Grafana dashboard | [grafana/dashboards/phase-5-3-web-search.json](../../grafana/dashboards/phase-5-3-web-search.json) |
| Runbook: SearXNG down | [docs/ops/runbooks/phase-5-3-searxng-down.md](./runbooks/phase-5-3-searxng-down.md) |
| Runbook: auto-detection broken | [docs/ops/runbooks/phase-5-3-auto-detection-broken.md](./runbooks/phase-5-3-auto-detection-broken.md) |
| Deployment postmortem | [docs/ops/phase-5-3-rollout.md](./phase-5-3-rollout.md) |

## What was surprising during deploy

These are documented in [docs/ops/phase-5-3-rollout.md](./phase-5-3-rollout.md)
but TL;DR:

1. **DNS sinkhole on the host** — systemd-resolved resolved public
   domains to TEST-NET-2 (198.18.0.0/15). Fix: SearXNG service got
   explicit `dns: [1.1.1.1, 8.8.8.8]` override.
2. **vllm 2026.x image has no `uwsgi.ini`** — the original cap_drop
   two-phase dance was based on an older image architecture. New image
   uses a `searxng` binary directly; cap_drop works from first boot.
3. **Jina E2E test skips on sinkhole hosts** — `is_safe_url` correctly
   refuses github.com when the host resolves it to a private IP. The
   test detects the sinkhole and marks itself skipped.

## Hardening knobs (operator)

- Quotas: `TOOLS_QUOTA_{SEARCH,FETCH,ADMIN}_DAILY` in `.env`.
- Provider order: `SEARCH_PROVIDER_ORDER` env var.
- Brave / Tavily / Jina keys optional — empty value = silent skip.
- `force_tool_use` is opt-in per command (`/search`); the default `/ask`
  lets the 4-layer defense decide.

## Known limitations

- **DDG fallback rate-limits aggressively** — fine for sporadic use,
  brittle under load. Default chain puts it third for this reason.
- **SearXNG upstream engines drift** — if Google or Bing change their
  HTML layout, SearXNG's engine modules need an upstream image bump.
  Tracked by the `SearXNGDown` / `ToolErrorRateHigh` alerts.
- **Non-deterministic LLM tool choice** — Layer 3's LLM is the only
  non-deterministic component. The `strong_yes → no search` counter
  catches sustained drift; one-off misses are expected.
