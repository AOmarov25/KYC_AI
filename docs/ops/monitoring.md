# Стек мониторинга (Prometheus + Alertmanager + exporters + Grafana)

## Компоненты

- **Prometheus**: `http://localhost:9090`
- **Alertmanager**: `http://localhost:9093`
- **cAdvisor**: `http://localhost:8088`
- **node-exporter**: `http://localhost:9100`
- **postgres-exporter**: `http://localhost:9187`
- **blackbox-exporter**: `http://localhost:9115`
- **Grafana**: `http://localhost:3000`

## Что уже настроено

- Prometheus собирает метрики с:
  - `traefik:8080/metrics`
  - `api-blue:8000/metrics`
  - `api-green:8000/metrics`
  - `telegram-bot:9108/metrics`
  - `litellm-proxy:4000/metrics`
  - `postgres-exporter:9187/metrics`
  - `node-exporter:9100/metrics`
  - `cadvisor:8080/metrics`
  - `prometheus:9090/metrics`
  - `blackbox-exporter:9115/probe` для:
    - `vault:8200/v1/sys/health`
    - `litellm-proxy:4000/health/liveliness`
    - `api-blue:8000/health/ready`
    - `api-green:8000/health/ready`

- Alert rules покрывают:
  - доступность сервисов: API / Telegram / postgres-exporter / node-exporter
  - probes: Vault, LiteLLM
  - давление по памяти хоста
  - SLO-подобные правила: API 5xx ratio, API p99 latency, ZeroClaw endpoint error rate

- Grafana provisioning включает:
  - преднастроенный Prometheus datasource
  - предзагруженные dashboards:
    - **KycAI Overview**
    - **KycAI Capacity Planning**

## Запуск

```bash
docker compose up -d prometheus alertmanager cadvisor node-exporter postgres-exporter blackbox-exporter grafana
```

## Примечания

- Alertmanager отправляет алерты `critical` и `warning` в отдельного Telegram escalation-бота через нативный `telegram_configs`.
- Заполните в `.env` следующие placeholders:
  - `ALERTMANAGER_TELEGRAM_BOT_TOKEN`
  - `ALERTMANAGER_TELEGRAM_CHAT_ID`
  - `ALERTMANAGER_TELEGRAM_THREAD_ID` (опционально; значение `0` отключает thread routing)
- Смените стандартные Grafana credentials через:
  - `GRAFANA_ADMIN_USER`
  - `GRAFANA_ADMIN_PASSWORD`

## Опциональный Open WebUI (безопасный режим по умолчанию)

```bash
docker compose --profile webui up -d open-webui
```

- Регистрация отключена по умолчанию (`ENABLE_SIGNUP=false`).
- Используются credentials LiteLLM proxy через environment placeholders.

---

## Phase 5.3 – 6A additions (2026-04-20)

Dashboards:
- `grafana/dashboards/phase-5-3-web-search.json` — tool call latency,
  provider win distribution, heuristic signals, Sources hygiene
- `grafana/dashboards/phase-6a-eval-trends.json` — 7d accuracy, per-
  category bars, failed-queries rate, last-run age

Alert rules:
- `prometheus/rules/phase_5_3_web_search.yml`
- `prometheus/rules/phase_6a_eval.yml`
- `prometheus/rules/litellm_tenancy.yml` (Phase 5.1)

Batch-job metrics (eval runs) land in `kyc-pushgateway:9091` and are
scraped by Prometheus under `job="pushgateway"`.
