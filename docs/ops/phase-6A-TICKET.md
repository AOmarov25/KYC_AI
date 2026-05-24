# Phase 6A — Automated Quality Eval Pipeline

**Status**: ✅ CLOSED 2026-04-20 22:52 UTC. Baseline 70% overall;
thresholds calibrated to baseline−10pp per user directive. Synthetic
regression verified (6 alerts pending within 30s, clear on revert).
**Prerequisite**: Phase 5.5 closed (`adbb796`); 141 unit tests green.
**Scope**: 6 commits building golden-dataset-based evaluation with
external ground truth, daily cron, Prometheus metrics, alerts.

## Motivation

Phase 5.4 reopen episode proved that regex-match smokes can give
false green. Human Telegram verification caught what automation did
not. Phase 6A closes the loop: golden dataset + ground-truth APIs
(Open-Meteo, CoinGecko, Wikipedia) with numeric tolerance and
invention detection, run daily, alert on regression.

## Commits

1. **`feat(eval): golden dataset + ground truth adapters`** — in progress
2. **`feat(eval): scorer + runner`**
3. **`feat(infra): cron job for daily eval run`**
4. **`feat(observability): prometheus metrics + grafana panel`**
5. **`feat(observability): alert rules for eval regressions`**
6. **`docs(ops): eval runbook`**

## Gate 1 Acceptance (close 6A)

- [ ] All 6 commits landed
- [ ] `docker compose exec kyc-telegram-bot-1 python -m kycai.eval` exits 0
- [ ] First automated run ≥ 85% accuracy
- [ ] Grafana dashboard populated
- [ ] Synthetic regression test: break prompt → alert fires
- [ ] +20 unit tests
- [ ] Phase 5.5 smoke unchanged (exit 0)
