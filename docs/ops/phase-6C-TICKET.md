# Phase 6C — Observability: Cost + Latency (TICKET — not started)

**Status**: Open, not started. Picks up after 6B CLOSED.
**Scope**: 5 commits — extended Prometheus metrics, cost+latency
Grafana dashboard, SLO alerts, weekly markdown cost report, runbook.

## Gate acceptance

- Dashboard populated with >=24h of data
- 3 alert rules verified via synthetic trigger
- First weekly report generated Sunday 23:00 (systemd timer or ofelia)
- 6A eval still green, 6B memory tests still green

## Commit plan (per Phase 6 brief)

1. `feat(observability): extended Prometheus metrics`
   - `kycai_llm_latency_seconds{model,role}` histogram
   - `kycai_tool_latency_seconds{tool,outcome}` histogram
   - `kycai_e2e_latency_seconds{handler}` histogram
   - `kycai_tokens_total{user_id,model,direction}` counter

2. `feat(grafana): Cost + Latency dashboard` — 8 panels per brief

3. `feat(alerts): latency SLO + cost spike rules`
   - KycAIE2ELatencyP95High (>15s for 10m)
   - KycAILLMLatencyRegression (P95 > 2× weekly avg)
   - KycAIUnexpectedTokenSpike (user >10× weekly avg in 1h)

4. `feat(ops): weekly cost report script`
   - `scripts/weekly_cost_report.py` writes `reports/weekly/{YYYY-WW}.md`
   - Sundays 23:00 via ofelia sidecar (reuse `kyc-eval-cron`)

5. `docs(ops): cost tracking runbook`

## Notes

- LiteLLM proxy already tracks per-user tokens (Phase 5.1 Gate 2). The
  `kycai_tokens_total` counter is additive — LiteLLM's metrics cover
  the proxy view; this adds the bot-process view (same numbers, but
  available alongside handler-level histograms).
- E2E latency = from inbound Telegram update to outbound reply. Wire
  via middleware.
