# Базовый SLO/SLI профиль

Эскалация через внешние каналы (Telegram / Slack) пока отложена. Документ фиксирует SLO/SLI и правила в Prometheus, чтобы закрыть техническую часть мониторинга и алертинга.

## API

- **Доступность**: >= 99.9% за 30 дней.
- **Задержка**: p99 < 500ms (без учёта `/health*`, `/metrics`, `/internal/startup-report`).
- **Ошибки**: доля 5xx < 1% в окне 5 минут.

## Telegram bot

- **Доступность**: endpoint `/metrics` доступен, `up{job="telegram-bot"}=1`.

## ZeroClaw

- **Доступность / error budget**: для `/api/zeroclaw*` доля 5xx < 2%.

## LiteLLM

- **Доступность**: blackbox probe на `/health/liveliness` должен быть успешным.

## Vault

- **Доступность**: blackbox probe на `/v1/sys/health` должен быть успешным.

## Docker host

- **Состояние инфраструктуры**:
  - `node-exporter` доступен;
  - `cadvisor` доступен;
  - память хоста < 85%.

---

## Phase 6A eval SLO (2026-04-20)

- Overall accuracy ≥ 60% (baseline − 10pp, baseline 82%)
- Any single category ≥ 40%
- No eval run staleness > 36h
- Skipped rate < 20% per category (flags external-API degradation)

Rules in `prometheus/rules/phase_6a_eval.yml`. Dashboard:
`Phase 6A — Eval Trends`. Runbook: `eval-runbook.md`.
