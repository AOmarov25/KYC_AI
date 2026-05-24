# Capacity planning + production E2E / chaos matrix

Merged from `capacity-planning-template.md`, `production-e2e-chaos.md`,
and `chaos-e2e-matrix.md` as part of Pass B.5 of the INT-2B docs sweep
(2026-04-21). All three were thin, thematically related planning
templates from the pre-Phase-5 era; kept as a single reference to
reduce navigation noise.

> **Status note (Phase 6A, 2026-04-21):** Live resilience behavior is
> verified today via `make smoke` (Phase 5.5 script) and the Phase 6A
> eval pipeline (ofelia cron). The content below remains valid as a
> planning template for future chaos/capacity exercises — it is not
> an active runbook.

---

## Part 1 — Capacity planning template

### Входные предпосылки

- API RPM (среднее / пик): `TBD`
- Telegram updates в минуту (среднее / пик): `TBD`
- Распределение LLM-запросов по маршрутам: simple/code/multimodal/70B: `TBD`
- Целевые SLO по latency/error: `TBD`

### Модель ёмкости (шаблон)

- Требуемое число pod'ов = `ceil(peak_rps / per_pod_rps * safety_factor)`
- Коэффициент запаса по умолчанию: `1.3`
- Rollout gate: если p95 и скорость сжигания error budget превышают порог — деплой блокируется

### Ожидаемые результаты

- requests & limits по CPU / memory для каждого сервиса
- пороги autoscaling
- оценка месячного infra-бюджета

---

## Part 2 — Production E2E + chaos matrix

### Сценарии отказа Telegram-бота

Матрица предназначена для pre-production прогонов в staging и может быть автоматизирована в CI/nightly.

- Отказ middleware: искусственно бросать исключения в access/rate-limit middleware и проверять корректный user-facing graceful response.
- Потеря Telegram API: принудительно вызывать ошибки `send_chat_action` / message edit и проверять best-effort поведение.
- Длинная обработка: эмулировать замедленные handlers и проверять отсутствие падений и корректные observability metrics.
- Отказ backend'а RateLimiter: симулировать Redis errors и проверять fail-open деградацию с warning logs.

### Стратегия Toxiproxy / mocks

- Redis: пустить bot → redis через Toxiproxy и инжектить `timeout`, `latency`, `reset_peer`.
- Postgres: пустить api → postgres через Toxiproxy и инжектить `down` + high latency.
- Telegram API: использовать mocks в unit/e2e tests для форсирования network и 5xx ошибок.

Локальная chaos-инфраструктура:
- `docker-compose.chaos.yml` поднимает Toxiproxy с proxy для `postgres` и `redis`.
- `ci/chaos/toxiproxy.json` хранит bootstrap-конфиг proxy в VCS.
- CI выполняет Toxiproxy smoke check, чтобы убедиться, что proxy подняты до начала тестов.

### Критерии graceful degradation и retry

- При падении critical dependencies (postgres/redis/vault) `/health/ready` должен возвращать `503`.
- При падении non-critical dependencies (vLLM/embedder) `/health/ready` должен возвращать `200 degraded`.
- Ошибки RateLimiter не должны блокировать handler execution; degraded flag должен фиксироваться в системе.

### Критерии приёмки DB migration contract

- Цепочка миграций должна быть линейной (`one root`, `one head`, корректный `down_revision`).
- Каждая revision обязана определять вызываемые `upgrade` и `downgrade`.
- Runtime-контракт в CI: `upgrade → downgrade → re-upgrade` против Postgres.
- Runtime budget в CI: общее время выполнения миграций должно оставаться ниже `MIGRATION_MAX_SECONDS`.

### Критерии rollout в CI/CD (blue-green)

1. Lint / tests
2. Сборка образа
3. Trivy scan уровня critical/high
4. Деплой в staging (`docker-compose.stage.yml`) + readiness gate
5. Деплой в production через blue-green switch
6. Автоматический rollback при провале health checks после переключения
7. SLO gate (запрос 5xx ratio из Prometheus) с автоматическим rollback

---

## Part 3 — Telegram E2E + chaos priorities

### P0 (обязательно)

- Redis down (полная недоступность): бот отвечает, fallback без cache, фиксируется degraded / incident
- Postgres down: операции БД дают контролируемую ошибку `service temporarily unavailable`
- Vault down (sign path): выпуск новых токенов недоступен, верификация существующих токенов продолжает работать по cache / JWKS
- LiteLLM down: AI / voice отвечают деградационным шаблоном
- Telegram API down: retry с backoff + enqueue для повторной отправки, при длительном сбое срабатывает alert

### P1

- Частичная потеря Redis-ключей
- Замедление Postgres
- Высокая latency Vault
- Частичные ошибки методов Telegram API

### SLA / SLO

- Bot response p95 < 3s (normal)
- Outage критичных команд: явная ошибка или подтверждённый async retry flow

### Артефакты прогона

- E2E report
- chaos timeline
- timeline алертов (Prometheus / Alertmanager / Grafana)
- ссылки на runbook'и
