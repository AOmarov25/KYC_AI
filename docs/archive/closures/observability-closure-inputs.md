# Актуальный статус реализации (done / in progress)

Документ синхронизирован с текущим состоянием кода и конфигов.

## Done (закрыто по коду)

1. **GitHub Secrets (baseline в CI/CD)**
   - Workflows используют `secrets.*` для Semgrep и deployment/DASP шагов.

2. **Kafka-first event baseline**
   - В compose поднят Kafka runtime (Redpanda).
   - В коде есть `KafkaEventBus` с флагом controlled rollout (`kafka_enabled`).

3. **Event contracts + EventBus abstraction**
   - Зафиксирован набор enterprise-topic контрактов и базовые схемы.

4. **Temporal как default scaffold для long-running workflows**
   - Добавлен default scaffold политик для `multi_step_llm` и `code_verify`.

5. **LiteLLM task-routing + fallback**
   - Реализована маршрутизация по `task_type` и fallback-цепочки по моделям.

6. **Self-reflector в агенте (второй проход для сложных задач)**
   - Включён для `code_analysis` и `multimodal_vision`.

7. **Multimodal adapter (vision/OCR-ready)**
   - Есть нормализация payload и валидация пути к файлу.

8. **ZeroClaw dependency cache**
   - SHA-256 pooled cache + symlink index + защита от traversal + LRU cleanup.

9. **MCP integration baseline через standardized adapter registry**
   - Есть протокол адаптера и реестр с `invoke(...)`.

10. **Alertmanager эскалация (Telegram baseline)**
    - Alertmanager маршрутизирует `warning/critical` в отдельного Telegram-бота.
    - Используются env placeholders для токена/чата/thread id.

11. **Интеграция 70B модели (логически отключена, инфраструктура готова)**
    - 70B tier маршрутизируется в 24B как контролируемый fallback.

12. **Хаос-тесты с toxiproxy (базовый контур)**
    - В CI есть сервис `toxiproxy` + smoke-check.

## In progress (частично закрыто, требуется эксплуатационное подтверждение)

1. **Сбор метрик в Prometheus для всех сервисов**
   - Есть stack + scrape jobs для API, bot, LiteLLM, postgres-exporter, node-exporter, cadvisor, blackbox probes (Vault/LiteLLM/API readiness).
   - Для полного closure нужен стабильный прогон в целевой среде и проверка качества метрик ZeroClaw/Vault по операционным сценариям.

2. **RED-метрики для всех endpoint/операций**
   - Базовые API RED-метрики (`requests`, `errors`, `latency`) реализованы middleware.
   - Нужна дальнейшая детализация по всем бизнес-операциям (особенно интеграционным потокам ZeroClaw/LiteLLM).

3. **SLO для ключевых сервисов**
   - Базовые SLO и alert rules зафиксированы.
   - Нужна эксплуатационная валидация SLI и возможная корректировка порогов по фактической нагрузке.

4. **Нагрузочный профиль + load/perf gate**
   - Есть отдельные load-like проверки и SLO gate в deploy-скрипте.
   - Полноценный performance gate требует регулярных нагрузочных прогонов на target-стенде.

5. **Анализ результатов и оптимизация**
   - Частично (есть базовые алерты/гейты и runbooks), но системная оптимизация требует накопленных метрик и повторяемых профилей нагрузки.

6. **Синхронизация документации с реализацией**
   - Базовая синхронизация поддерживается в этом документе и связанных README/roadmap-файлах.
   - Полная эксплуатационная документация (детальные playbooks/арх-диаграммы в разрезе env) остаётся в backlog.

## Короткий итог

- **По коду:** event-driven/agentic baseline закрыт.
- **По эксплуатации:** observability + SLO/load остаются в фазе hardening (нужны прогоны и подтверждение на целевой инфраструктуре).
