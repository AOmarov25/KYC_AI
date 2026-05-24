# Полный code review (2026-03-18)

## Контекст и цель

Запрос: сделать полный обзор кода и дать практический план, что улучшить/добавить/убрать, с акцентом на:

- Observability до production-уровня
- Полное покрытие RED-метрик
- SLO/SLI эксплуатационная валидация
- Нагрузочный профиль и perf-gate как регулярный процесс
- Анализ результатов и оптимизация
- Документация уровня эксплуатации
- Remote 70B runtime
- Open WebUI production hardening
- Крипто-оплаты
- Capacity planning
- Какие тесты добавить

---

## Executive summary

Кодовая база уже имеет хороший baseline по API/боту/observability/CI, но на уровне production-операций есть разрыв между **наличием компонентов** и **закрытием эксплуатационного контура end-to-end**.

Ключевой вывод:

1. **Observability есть, но неполный RED-контур**: есть счетчики/латентность API и базовые readiness-метрики, но отсутствуют метрики насыщения и многие бизнес/очередные SLI.
2. **SLO формально задекларированы и есть alert rules**, но нет полноценного процесса регулярной валидации error budget и post-deploy SLO-gates.
3. **Remote 70B runtime пока template/placeholder**: в рантайме 70b маршрут принудительно ведет в 24b.
4. **Open WebUI включается безопасно по умолчанию**, но production-hardening в Helm-шаблонах недоведен (securityContext/resources/probes/network policies).
5. **Крипто-оплаты частично готовы только как схема+док-шаблон**; отсутствует рабочий API/webhook/idempotency flow.
6. **Capacity planning и perf-gate есть в виде шаблонов и частичных проверок**, но не как постоянный автоматизированный цикл с трендами и бюджетами.

---

## Что улучшить/добавить/убрать

### Что улучшить (по коду)

1. Добавить единый слой доменных метрик (API + Telegram + ZeroClaw + billing) с общими labels (`env`, `service`, `route_group`, `plan`).
2. Добавить middleware/инструментирование для явного подсчета RED-потоков по ключевым доменам:
   - Requests/Errors/Duration для API роутов
   - Requests/Errors/Duration для Telegram handlers
   - Requests/Errors/Duration для ZeroClaw операций provision/start/stop/deprovision
3. Добавить saturation-метрики (очереди, pool utilization, rate-limit hits, cache hit/miss).
4. Перевести SLO-проверки из «только alert rules» в процесс:
   - pre-release burn-rate simulation
   - post-deploy SLO verification window
   - weekly SLO review artefacts.
5. Встроить регулярный perf-gate в CI/CD (k6/Locust + пороги p95/p99/error rate + regression fail).
6. Доделать 70B runtime как отдельный production path с circuit breaker/fallback/таймаутами.
7. Довести Open WebUI hardening в Helm (security context, probes, resources, ingress security headers, auth policy).
8. Реализовать production-контур крипто-оплат (invoice lifecycle, webhook verification, idempotency, reconciliation).
9. Закрыть capacity planning как код: профили нагрузки, автопересчет лимитов, проверка against budget/SLO.

### Что добавить

- `tests/perf/` с нагрузочными сценариями и baseline snapshots.
- `scripts/slo/` для расчета error budget burn из Prometheus API.
- `docs/ops/` комплект runbook’ов с severity matrix, ownership, on-call playbooks.
- `src/kycai/billing/` (invoices, transactions, webhook handlers, reconciliation jobs).
- `src/kycai/observability/domain_metrics.py` и единые helper’ы для метрик.

### Что убрать/ограничить

- Убрать «тихие degraded paths» без явного алертинга и budget impact.
- Ограничить неструктурированные labels (избегать high-cardinality значений user_id/chat_id в Prometheus).
- Убрать placeholder-формулировки в production docs, где функционал уже должен быть операционно подтвержден.

---

## Что уже сделано в репозитории (факты)

1. Базовая API observability реализована: middleware считает `kycai_api_requests_total` и `kycai_api_latency_ms`.
2. Есть readiness health для postgres/redis/vault/vllm/embedder с разделением critical/non-critical.
3. Есть SLO/alert rules в Prometheus (ошибки, latency, availability).
4. Есть CI с линтами/тестами/security scan и отдельный deploy blue-green workflow c rollback guard.
5. 70B маршрут в коде сейчас отключен и направлен в 24B.
6. Open WebUI задизейблен по умолчанию и имеет базовые secure-default env.
7. Есть billing-таблицы в миграциях и шаблон USDT-платежей в документации.

---

## GAP-анализ по вашим пунктам

### 1) Observability до production-уровня

**Статус:** частично.

**Гэп:**
- Отсутствует единая taxономия метрик по доменным потокам.
- Не хватает saturation-метрик и сервисных golden signals вне API.
- Нет формализованной связи «алерт -> runbook step -> owner -> SLA реакции» в кодо-ориентированном виде.

**Что можно сделать только кодом:**
- Добавить доменные метрики и standard labels.
- Добавить экспортеры/инструментирование очередей, retry counters, circuit breaker state.
- Добавить snapshot endpoint/artefact для weekly SLI exports.

### 2) Полное покрытие RED-метрик

**Статус:** частично.

**Гэп по RED:**
- API: mostly covered.
- Telegram handlers: нет полного пер-handler RED.
- ZeroClaw lifecycle: нет явных RED на операции жизненного цикла.
- Billing/payments: нет RED (пока нет runtime).

**Код-only действия:**
- Middleware для aiogram handler metrics.
- Instrumentation decorators для ZeroClaw service methods.
- RED для webhook-платежей после реализации billing API.

### 3) SLO/SLI эксплуатационная валидация

**Статус:** частично.

**Гэп:**
- SLO-файл и алерты есть, но нет полного цикла эксплуатационной валидации (budget policy, weekly review, release gate history).

**Код-only действия:**
- Скрипт автоматического расчета burn rates по периодам (1h/6h/24h/30d).
- CI job, который прикладывает SLI-отчет как артефакт.
- Gate в deployment workflow: блокировать rollout при burn-rate выше порога.

### 4) Нагрузочный профиль и perf-gate как регулярный процесс

**Статус:** baseline есть, production-процесс не закрыт.

**Гэп:**
- Есть отдельные «load-like» тесты, но они не дают системного профиля API/бота под production workload.
- Нет обязательного perf baseline/регрессии в CI с историей результатов.

**Код-only действия:**
- Добавить k6/Locust сценарии (chat, code, rag, zeroclaw lifecycle).
- Добавить perf thresholds (p95/p99/error_rate/throughput) и regression check.
- Сохранять результаты в artifacts + парсинг в summary.

### 5) Анализ результатов и оптимизация

**Статус:** частично.

**Гэп:**
- Недостаточно автоматизирована «петля» measure → analyze → optimize → verify.

**Код-only действия:**
- Скрипт автоанализа latency histograms и slow-route ranking.
- Автоматический вывод топ-5 деградаций между baseline и PR.
- Правила «если regression > X%, создать issue/блокировать merge».

### 6) Документация уровня эксплуатации (полный комплект)

**Статус:** много документов уже есть, но комплект не унифицирован в единую ops-систему.

**Гэп:**
- Нет единого «Operations Handbook» с картой сервисов, SLO, алертов, эскалации, DR, capacity, change management.

**Код-only действия:**
- Собрать `docs/ops/README.md` как индекс.
- Стандартизировать runbook template (symptoms, dashboards, mitigation, rollback, owner, postmortem).
- Добавить «Definition of Ready for Production» checklist и автоматические ссылки на проверки.

### 7) Remote 70B runtime

**Статус:** не закрыто.

**Гэп:**
- 70B логически отключен в provider tier map.
- Есть только конфиг-плейсхолдеры и документ-шаблон.

**Код-only действия:**
- Реализовать dynamic tier map с feature flag `REMOTE_70B_ENABLED`.
- Добавить отдельный healthcheck 70b endpoint и fallback policy (timeout, retry, circuit open).
- Ввести RED-метрики по маршруту 70b (req/error/latency).
- Добавить integration tests: normal path, timeout fallback, auth failure fallback.

### 8) Open WebUI production hardening

**Статус:** baseline secure-default, hardening не завершен.

**Гэп:**
- В Deployment template нет явного `securityContext`, `resources`, `liveness/readiness`, `pod disruption budget`, network policy.
- Ingress не содержит обязательных security headers/rate limit/policy defaults.

**Код-only действия:**
- Добавить `runAsNonRoot`, `readOnlyRootFilesystem`, `allowPrivilegeEscalation: false`, `seccompProfile`.
- Добавить requests/limits, probes, PDB, anti-affinity.
- Добавить ingress annotations для rate-limit и security headers.

### 9) Крипто-оплаты (доделать)

**Статус:** schema+template, runtime не готов.

**Гэп:**
- Нет API для invoice create/confirm.
- Нет webhook endpoint с подписью, replay protection, idempotency.
- Нет reconciliation job и dispute-handling.

**Код-only действия:**
- Реализовать `billing` сервис + репозитории + API.
- Реализовать webhook verifier + idempotent upsert в `billing_transactions`.
- Добавить state machine invoice (`pending -> paid -> activated` + terminal states).
- Добавить audit events и метрики платежного контура.

### 10) Capacity planning (доделать)

**Статус:** template есть, operational loop не завершён.

**Гэп:**
- Нет автоматического связывания фактического профиля нагрузки с requests/limits/HPA параметрами.

**Код-only действия:**
- Скрипт расчета capacity из telemetry snapshots.
- Автоматическое сравнение plan vs actual utilization + рекомендации.
- Gate на изменение лимитов только при обновленном capacity report.

---

## Что можно сделать, работая только с кодом (приоритетный backlog)

### P0 (1-2 спринта)

1. Полный RED для Telegram + ZeroClaw.
2. Perf gate в CI (k6/Locust + пороги + regression check).
3. SLO burn-rate script + deploy gate.
4. Remote 70B feature-flag runtime + fallback + health + tests.

### P1

5. Open WebUI hardening в Helm chart.
6. Billing API + webhook + idempotency + audit trail.
7. Unified ops docs index + production readiness checklist.

### P2

8. Capacity auto-calculation scripts.
9. Автоматический weekly SLI/SLO reporting.
10. Автоматизированный performance trend analysis.

---

## Какие тесты ещё добавить

### A. Observability/RED

1. Тест корректности labels (без high-cardinality).
2. Тест, что каждый critical handler инкрементит request/error/duration.
3. Тест negative paths: исключения действительно отражаются в error counters.
4. Golden test на `/metrics` format compatibility.

### B. SLO/SLI

5. Contract-тест правил Prometheus (валидность выражений + label schema).
6. Тесты burn-rate script на synthetic time-series.
7. E2E тест release-gate: при нарушении SLO deploy workflow блокируется.

### C. Performance

8. Smoke perf test на PR (короткий).
9. Nightly soak test (30-60 мин) на staging profile.
10. Regression test: p95/p99 и throughput не хуже baseline более чем на N%.
11. Memory leak guard test (длинная серия запросов).

### D. Remote 70B

12. Integration test: `REMOTE_70B_ENABLED=true` маршрутизация действительно уходит в 70b.
13. Timeout/failure fallback test: 70b -> 24b с корректными метриками.
14. Test на circuit breaker thresholds.

### E. Open WebUI hardening

15. Helm unit tests (template assertions) на securityContext/probes/resources.
16. Policy-as-code tests (OPA/conftest) для ingress security требований.

### F. Billing/crypto

17. Webhook signature verification tests (валидная/невалидная/просроченная подпись).
18. Idempotency tests по `(provider, provider_tx_id)`.
19. Replay protection tests.
20. Invoice state machine tests (включая race conditions).
21. Reconciliation job tests на расхождениях chain vs internal ledger.

### G. Capacity planning

22. Тесты capacity calculator на edge-cases (burst, skewed traffic, partial outage).
23. Тест, что изменение лимитов требует актуального capacity report.

---

## Риски и анти-паттерны, которые стоит устранить

1. «Есть документ/шаблон» ≠ «есть production runtime». Это нужно явно различать в статусах.
2. Отсутствие perf-trend history ведет к незаметным регрессиям.
3. Без billing idempotency/reconciliation риски двойной активации и финансовых расхождений.
4. Без полноценного hardening Open WebUI остаётся повышенный surface area.

---

## Итог

Если ограничиться только кодом, уже в ближайшие 1-2 спринта реально закрыть большую часть критичного операционного гэпа:

- RED и SLO в полноценный автоматизированный цикл,
- регулярный perf-gate,
- рабочий remote 70b path,
- production-hardening Open WebUI,
- каркас production billing (крипто-оплаты).

Это даст измеримый прирост эксплуатационной зрелости без ожидания организационных изменений.
